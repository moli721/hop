package api

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
)

const (
	telegramIdleWait = 5 * time.Second
	telegramSendPace = time.Second
)

// No Telegram response or transport error is exposed: both may contain the bot token.
var telegramHTTPClient = &http.Client{Timeout: 35 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

// telegramRateLimitError carries only a validated delay, never Telegram's description.
type telegramRateLimitError struct{ RetryAfter time.Duration }

func (e *telegramRateLimitError) Error() string { return "Telegram rate limited the request" }

// telegramMethods are the only Bot API calls the panel makes.
var telegramMethods = []string{"getUpdates", "sendMessage", "answerCallbackQuery", "setMyCommands"}

// telegramCommands is the menu Telegram shows when "/" is typed.
var telegramCommands = []map[string]string{
	{"command": "menu", "description": "菜单与整体仪表盘"},
	{"command": "nodes", "description": "机器列表"},
	{"command": "routes", "description": "链路列表"},
	{"command": "singbox", "description": "节点列表"},
	{"command": "cancel", "description": "取消当前操作"},
}

func telegramCall(ctx context.Context, token, method string, payload, result any) error {
	if !slices.Contains(telegramMethods, method) {
		return errors.New("unsupported Telegram method")
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return errors.New("cannot encode Telegram request")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "https://api.telegram.org/bot"+token+"/"+method, bytes.NewReader(body))
	if err != nil {
		return errors.New("cannot create Telegram request")
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := telegramHTTPClient.Do(req)
	if err != nil {
		return errors.New("Telegram connection failed")
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusTooManyRequests {
		var envelope struct {
			Parameters struct {
				RetryAfter int64 `json:"retry_after"`
			} `json:"parameters"`
		}
		err := json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&envelope)
		delay := time.Duration(0)
		// Longer limits are not retried here: never sleep unboundedly or retry earlier than requested.
		if err == nil && envelope.Parameters.RetryAfter >= 1 && envelope.Parameters.RetryAfter <= 60 {
			delay = time.Duration(envelope.Parameters.RetryAfter) * time.Second
		}
		return &telegramRateLimitError{RetryAfter: delay}
	}
	if resp.StatusCode != http.StatusOK {
		return errors.New("Telegram request rejected")
	}
	var envelope struct {
		OK     bool            `json:"ok"`
		Result json.RawMessage `json:"result"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 2<<20)).Decode(&envelope); err != nil || !envelope.OK {
		return errors.New("invalid Telegram response")
	}
	if result != nil {
		if err := json.Unmarshal(envelope.Result, result); err != nil {
			return errors.New("invalid Telegram result")
		}
	}
	return nil
}

type telegramBotUser struct {
	ID    int64 `json:"id"`
	IsBot bool  `json:"is_bot"`
}
type telegramBotChat struct {
	ID   int64  `json:"id"`
	Type string `json:"type"`
}
type telegramBotMessage struct {
	From telegramBotUser `json:"from"`
	Chat telegramBotChat `json:"chat"`
	Text string          `json:"text"`
}
type telegramBotCallback struct {
	ID      string              `json:"id"`
	From    telegramBotUser     `json:"from"`
	Message *telegramBotMessage `json:"message"`
	Data    string              `json:"data"`
}
type telegramUpdate struct {
	ID       int64                `json:"update_id"`
	Message  *telegramBotMessage  `json:"message"`
	Callback *telegramBotCallback `json:"callback_query"`
}

func telegramWait(ctx context.Context, d time.Duration) bool {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}

// RunTelegram answers the person the bot belongs to, and waits while there is
// nobody. Only one program may read a bot's messages, so it does not even look
// at them unless the admin turned this on.
func (s *Server) RunTelegram(ctx context.Context) {
	// Telegram forgets an update once a later one is asked for. One that comes
	// again after a restart does no harm: confirmations are gone by then.
	var offset int64
	var token, commandsFor string // commandsFor is the token whose "/" menu has been set
	failing := false
	for ctx.Err() == nil {
		bot, err := s.telegram.current(ctx)
		if err != nil || bot.Actor == 0 {
			telegramWait(ctx, telegramIdleWait)
			continue
		}
		if bot.Token != token {
			token, offset = bot.Token, 0
		}
		if commandsFor != token && telegramCall(ctx, token, "setMyCommands", map[string]any{"commands": telegramCommands}, nil) == nil {
			commandsFor = token
		}
		var updates []telegramUpdate
		err = telegramCall(ctx, token, "getUpdates", map[string]any{"offset": offset, "timeout": 25, "limit": 50, "allowed_updates": []string{"message", "callback_query"}}, &updates)
		if err != nil {
			if !failing && ctx.Err() == nil {
				s.log.Warn("cannot read the Telegram bot's messages; is another program using it?", "error", err)
			}
			failing = true
			telegramWait(ctx, telegramIdleWait)
			continue
		}
		failing = false
		for _, update := range updates {
			if update.ID < offset {
				continue
			}
			if now, err := s.telegram.current(ctx); err != nil || now != bot {
				break
			}
			offset = update.ID + 1
			s.processTelegramUpdate(ctx, bot, update)
		}
		// Also bounds request rates for an empty immediate response.
		telegramWait(ctx, 100*time.Millisecond)
	}
}

func (s *Server) processTelegramUpdate(ctx context.Context, bot service.TelegramBot, update telegramUpdate) {
	var from telegramBotUser
	var chat telegramBotChat
	var command string
	if update.Message != nil {
		from, chat, command = update.Message.From, update.Message.Chat, update.Message.Text
	} else if update.Callback != nil && update.Callback.Message != nil {
		from, chat, command = update.Callback.From, update.Callback.Message.Chat, update.Callback.Data
	} else {
		return
	}
	if from.IsBot || from.ID != bot.Actor || chat.Type != "private" || chat.ID != from.ID {
		return
	}
	if update.Callback != nil {
		if err := telegramCall(ctx, bot.Token, "answerCallbackQuery", map[string]any{"callback_query_id": update.Callback.ID}, nil); err != nil {
			s.log.Debug("Telegram callback acknowledgement failed")
		}
	}
	s.telegramDirect(ctx, bot, strings.TrimSpace(command), update.Callback != nil)
}

func (s *Server) telegramMenu(page string) telegramButtons {
	menu := telegramButtons{
		{tgButton("整体仪表盘", "dashboard"), tgButton("链路", "routes")},
		{tgButton("机器", "nodes"), tgButton("节点", "singbox")},
		{tgButton("链路流量", "traffic:0")},
	}
	// Telegram refuses a message with a page that is not served over HTTPS.
	if base := s.svc.PublicURL(); strings.HasPrefix(base, "https://") {
		menu = append(menu, []map[string]any{{"text": "打开内嵌面板 · 查看与管理", "web_app": map[string]string{"url": base + "/telegram?tab=" + page}}})
	}
	return menu
}

func telegramPercent(used, total *int64) string {
	if used == nil || total == nil || *total <= 0 {
		return "未知"
	}
	return fmt.Sprintf("%.0f%%", float64(*used)*100/float64(*total))
}
func telegramCPUPercent(cpu *float64) string {
	if cpu == nil {
		return "未知"
	}
	return fmt.Sprintf("%.0f%%", *cpu)
}
func telegramNodeStatus(status model.NodeStatus) string {
	switch status {
	case model.StatusOnline:
		return "在线"
	case model.StatusOffline:
		return "离线"
	default:
		return "状态未知"
	}
}

// NotifyTelegram pushes an alert to wherever Hop's own alerts go. Without a
// bot it does nothing: that is not worth an error.
// Alerts carry no menu: one under every alert buries the alerts themselves,
// and /start brings it back.
func (s *Server) NotifyTelegram(ctx context.Context, text string) error {
	bot, err := s.svc.TelegramBot(ctx)
	if err != nil || bot.Token == "" {
		return err
	}
	return s.sendTelegram(ctx, bot, text, nil)
}

// sendTelegram paces every message, which also spaces adjacent updates. Only
// explicit 429s retry: retrying uncertain transport failures could duplicate
// messages.
func (s *Server) sendTelegram(ctx context.Context, bot service.TelegramBot, text string, buttons telegramButtons) error {
	payload := map[string]any{"chat_id": bot.Chat, "text": telegramMessageText(text), "protect_content": true}
	if buttons != nil {
		payload["reply_markup"] = map[string]any{"inline_keyboard": buttons}
	}
	delay := telegramSendPace
	for attempt := 0; ; attempt++ {
		if !telegramWait(ctx, delay) {
			return ctx.Err()
		}
		if now, err := s.svc.TelegramBot(ctx); err != nil || now != bot {
			return errors.New("Telegram settings changed")
		}
		err := telegramCall(ctx, bot.Token, "sendMessage", payload, nil)
		var limited *telegramRateLimitError
		if !errors.As(err, &limited) || limited.RetryAfter <= 0 || attempt == 2 {
			return err
		}
		delay = limited.RetryAfter
	}
}

func telegramDisplayName(name string) string {
	chars := []rune(strings.Join(strings.Fields(name), " "))
	if len(chars) > 80 {
		return string(chars[:79]) + "…"
	}
	return string(chars)
}

// Telegram's 4096 limit is conservatively measured in UTF-16 units; leave space
// for the truncation notice and never split a multibyte character or surrogate pair.
func telegramMessageText(text string) string {
	units := 0
	for pos, r := range text {
		width := 1
		if r > 0xffff {
			width = 2
		}
		if units+width > 3900 {
			return text[:pos] + "\n…更多内容请打开面板。"
		}
		units += width
	}
	return text
}
