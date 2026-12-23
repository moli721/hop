package api

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

const testBotToken = "123:sample-token"

// setTelegram stores the bot as Hop's alert settings do.
func setTelegram(t *testing.T, st *store.Store, enabled bool, chat string) {
	t.Helper()
	raw, err := json.Marshal(map[string]any{"telegram": map[string]any{"enabled": enabled, "bot_token": testBotToken, "chat_id": chat}})
	if err != nil {
		t.Fatal(err)
	}
	if err := st.SetSetting(t.Context(), "alert_config", string(raw)); err != nil {
		t.Fatal(err)
	}
}

func setTelegramControl(t *testing.T, svc *service.Service, on bool) {
	t.Helper()
	cfg, err := svc.AlertSettings(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	cfg.TelegramControl = on
	if err := svc.SetAlertSettings(t.Context(), cfg); err != nil {
		t.Fatal(err)
	}
}

// newTelegramServer lets person 42 manage forwarding from Telegram.
func newTelegramServer(t *testing.T) *Server {
	t.Helper()
	s, st := newTestServer(t)
	setTelegram(t, st, true, "42")
	setTelegramControl(t, s.svc, true)
	return s
}

func signedTelegramData(token string, id int64, stamp time.Time) string {
	v := url.Values{"auth_date": {strconv.FormatInt(stamp.Unix(), 10)}, "user": {`{"id":` + strconv.FormatInt(id, 10) + `}`}, "query_id": {"test"}}
	var lines []string
	for k := range v {
		lines = append(lines, k+"="+v.Get(k))
	}
	slices.Sort(lines)
	secret := hmac.New(sha256.New, []byte("WebAppData"))
	secret.Write([]byte(token))
	mac := hmac.New(sha256.New, secret.Sum(nil))
	mac.Write([]byte(strings.Join(lines, "\n")))
	v.Set("hash", hex.EncodeToString(mac.Sum(nil)))
	return v.Encode()
}

func telegramAuth(t *testing.T, s *Server, raw string) *httptest.ResponseRecorder {
	t.Helper()
	return call(t, s.Handler(), "POST", "/api/telegram/auth", "", "192.0.2.42", map[string]string{"init_data": raw})
}

// telegramLogin opens the page as person 42 and returns the session.
func telegramLogin(t *testing.T, s *Server) string {
	t.Helper()
	w := telegramAuth(t, s, signedTelegramData(testBotToken, 42, time.Now()))
	if w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
	return decode[struct{ Token string }](t, w).Token
}

func telegramCallAPI(t *testing.T, s *Server, session, method, path string, body any) *httptest.ResponseRecorder {
	t.Helper()
	r := request(t, method, "/api/telegram"+path, "", "192.0.2.42", body)
	r.Header.Set("Authorization", "Bearer "+session)
	return serve(s.Handler(), r)
}

func TestTelegramValidation(t *testing.T) {
	now := time.Now()
	raw := signedTelegramData(testBotToken, 99, now)
	id, _, err := validateTelegramInit(raw, testBotToken, now)
	if err != nil || id != 99 {
		t.Fatal("valid signature rejected", err)
	}
	for _, v := range []string{
		"", raw + "&user=duplicate", signedTelegramData("other", 99, now), signedTelegramData(testBotToken, -1, now),
		signedTelegramData(testBotToken, 99, now.Add(-6*time.Minute)), signedTelegramData(testBotToken, 99, now.Add(time.Minute)),
	} {
		if _, _, err := validateTelegramInit(v, testBotToken, now); err == nil {
			t.Fatal("accepted invalid init data")
		}
	}
}

func TestTelegramSessions(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	if w := telegramAuth(t, s, signedTelegramData(testBotToken, 100, time.Now())); w.Code != 401 {
		t.Fatal("somebody else got in")
	}
	raw := signedTelegramData(testBotToken, 42, time.Now().Add(-time.Second))
	w := telegramAuth(t, s, raw)
	if w.Code != 200 || strings.Contains(w.Body.String(), testBotToken) {
		t.Fatal(w.Code, w.Body)
	}
	session := decode[struct{ Token string }](t, w).Token
	if w = telegramAuth(t, s, raw); w.Code != 401 {
		t.Fatal("a login worked twice")
	}
	works := func(session string) bool {
		t.Helper()
		switch w := telegramCallAPI(t, s, session, "GET", "/nodes", nil); w.Code {
		case http.StatusOK:
			return true
		case http.StatusUnauthorized:
			return false
		default:
			t.Fatal(w.Code, w.Body)
			return false
		}
	}
	if !works(session) || works("invalid") || works("") {
		t.Fatal("session check")
	}

	// Every change of the bot's settings ends the sessions, also once undone.
	for name, change := range map[string][2]func(){
		"control off":  {func() { setTelegramControl(t, s.svc, false) }, func() { setTelegramControl(t, s.svc, true) }},
		"bot off":      {func() { setTelegram(t, st, false, "42") }, func() { setTelegram(t, st, true, "42") }},
		"other person": {func() { setTelegram(t, st, true, "43") }, func() { setTelegram(t, st, true, "42") }},
		"a group":      {func() { setTelegram(t, st, true, "-42") }, func() { setTelegram(t, st, true, "42") }},
		"a channel":    {func() { setTelegram(t, st, true, "@channel") }, func() { setTelegram(t, st, true, "42") }},
	} {
		s.telegram.used = map[string]time.Time{}
		session := telegramLogin(t, s)
		change[0]()
		if works(session) {
			t.Fatalf("%s: the session survived", name)
		}
		s.telegram.used = map[string]time.Time{}
		if name != "other person" {
			if w := telegramAuth(t, s, signedTelegramData(testBotToken, 42, time.Now())); w.Code != 401 || !strings.Contains(w.Body.String(), "没有开启") {
				t.Fatalf("%s: %d %s", name, w.Code, w.Body)
			}
		}
		change[1]()
		if works(session) {
			t.Fatalf("%s: the session came back", name)
		}
		s.limiter = newRateLimiter(10, time.Minute)
	}

	session = telegramLogin(t, s)
	s.telegram.sessions[session] = time.Now().Add(-time.Second)
	if works(session) {
		t.Fatal("expired session accepted")
	}
}

// Real handlers behind a Telegram session: what it may change it changes, and
// the audit log says it came from there.
func TestTelegramManagesMachines(t *testing.T) {
	s := newTelegramServer(t)
	st := s.svc.Store()
	node := addMachineAt(t, st, "TG 测试机器", closedPort(t))
	path := "/nodes/" + idText(node.ID)
	session := telegramLogin(t, s)
	if w := telegramCallAPI(t, s, session, "GET", "/nodes", nil); w.Code != 200 || !strings.Contains(w.Body.String(), "TG 测试机器") {
		t.Fatal(w.Code, w.Body)
	}
	if w := telegramCallAPI(t, s, session, "PUT", path, map[string]any{"port_end": 20100}); w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
	if got, err := st.NodeByID(t.Context(), node.ID); err != nil || got.PortEnd != 20100 {
		t.Fatal(got, err)
	}
	for _, e := range [][2]string{{"POST", "/nodes"}, {"DELETE", path}} {
		if w := telegramCallAPI(t, s, session, e[0], e[1], map[string]any{}); w.Code != 404 && w.Code != 405 {
			t.Fatal(e, w.Code)
		}
	}
	entries := audits(t, st, "node.update")
	if len(entries) != 1 || entries[0].Actor != "telegram:42" || entries[0].IP != "192.0.2.42" {
		t.Fatalf("%+v", entries)
	}
}
