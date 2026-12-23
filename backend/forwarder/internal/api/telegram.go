package api

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/service"
)

const (
	telegramSessionTTL = 30 * time.Minute
	telegramLoginTTL   = 5 * time.Minute
)

// telegramState is what the Telegram side remembers. All but the spent logins
// belongs to one bot and one person, and goes when either changes.
type telegramState struct {
	svc *service.Service

	mu            sync.Mutex
	bot           service.TelegramBot
	generation    uint64
	wizard        *telegramWizard
	confirmations map[string]telegramConfirmation
	sessions      map[string]time.Time // token -> expiry
	used          map[string]time.Time // login already spent -> when it would have expired
}

func newTelegramState(svc *service.Service) *telegramState {
	t := &telegramState{svc: svc, used: map[string]time.Time{}}
	t.revoke()
	return t
}

func (t *telegramState) revoke() {
	t.generation++
	t.wizard = nil
	t.confirmations = map[string]telegramConfirmation{}
	t.sessions = map[string]time.Time{}
}

// refresh follows the bot's settings, which Hop's admin writes. The caller
// holds the lock.
func (t *telegramState) refresh(ctx context.Context) error {
	bot, err := t.svc.TelegramBot(ctx)
	if err == nil && bot != t.bot {
		t.bot = bot
		t.revoke()
	}
	return err
}

func (t *telegramState) current(ctx context.Context) (service.TelegramBot, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	err := t.refresh(ctx)
	return t.bot, err
}

var errTelegramLogin = errors.New("invalid Telegram data")

// validateTelegramInit checks what Telegram signed for the page and returns
// who opened it and the signature, which stands for this one login.
func validateTelegramInit(raw, token string, now time.Time) (int64, string, error) {
	if len(raw) > 16384 {
		return 0, "", errTelegramLogin
	}
	v, err := url.ParseQuery(raw)
	if err != nil {
		return 0, "", errTelegramLogin
	}
	lines := make([]string, 0, len(v))
	for k, values := range v {
		if len(values) != 1 {
			return 0, "", errTelegramLogin
		}
		if k != "hash" {
			lines = append(lines, k+"="+values[0])
		}
	}
	slices.Sort(lines)
	secret := hmac.New(sha256.New, []byte("WebAppData"))
	secret.Write([]byte(token))
	mac := hmac.New(sha256.New, secret.Sum(nil))
	mac.Write([]byte(strings.Join(lines, "\n")))
	hash, err := hex.DecodeString(v.Get("hash"))
	if err != nil || !hmac.Equal(hash, mac.Sum(nil)) {
		return 0, "", errTelegramLogin
	}
	stamp, err := strconv.ParseInt(v.Get("auth_date"), 10, 64)
	if err != nil || stamp > now.Unix() || now.Unix()-stamp > int64(telegramLoginTTL/time.Second) {
		return 0, "", errTelegramLogin
	}
	var user struct {
		ID    int64 `json:"id"`
		IsBot bool  `json:"is_bot"`
	}
	if json.Unmarshal([]byte(v.Get("user")), &user) != nil || user.ID <= 0 || user.IsBot {
		return 0, "", errTelegramLogin
	}
	if chatType := v.Get("chat_type"); chatType != "" && chatType != "private" && chatType != "sender" {
		return 0, "", errTelegramLogin
	}
	return user.ID, hex.EncodeToString(hash), nil
}

// handleTelegramAuth exchanges what Telegram signed for a session. Each login
// works once.
func (s *Server) handleTelegramAuth(w http.ResponseWriter, r *http.Request) {
	var req struct {
		InitData string `json:"init_data"`
	}
	if !readBody(w, r, &req) {
		return
	}
	t := s.telegram
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.refresh(r.Context()) != nil || t.bot.Actor == 0 {
		writeError(w, http.StatusUnauthorized, "没有开启用 Telegram 管理转发")
		return
	}
	now := time.Now()
	actor, hash, err := validateTelegramInit(req.InitData, t.bot.Token, now)
	if err != nil || actor != t.bot.Actor {
		writeError(w, http.StatusUnauthorized, "Telegram 身份验证失败，请重新打开面板")
		return
	}
	dropExpired(t.used, now)
	dropExpired(t.sessions, now)
	if _, spent := t.used[hash]; spent {
		writeError(w, http.StatusUnauthorized, "登录数据已使用，请从 Bot 重新打开面板")
		return
	}
	token, err := cryptox.RandomToken(32)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "创建会话失败")
		return
	}
	expires := now.Add(telegramSessionTTL)
	t.used[hash] = now.Add(telegramLoginTTL)
	t.sessions[token] = expires
	writeJSON(w, http.StatusOK, map[string]any{"token": token, "expires_at": expires})
}

func dropExpired(entries map[string]time.Time, now time.Time) {
	for key, expires := range entries {
		if !expires.After(now) {
			delete(entries, key)
		}
	}
}

// requireTelegram lets in the person the bot belongs to.
func (s *Server) requireTelegram(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		token, _ := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		t := s.telegram
		t.mu.Lock()
		err := t.refresh(r.Context())
		valid := err == nil && t.sessions[token].After(time.Now())
		actor := t.bot.Actor
		t.mu.Unlock()
		if !valid {
			writeError(w, http.StatusUnauthorized, "Telegram 会话已失效，请重新打开")
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), actorKey, telegramActor(actor))))
	})
}

func telegramActor(id int64) string { return "telegram:" + idText(id) }
