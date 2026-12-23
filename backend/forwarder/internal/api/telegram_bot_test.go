package api

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
	"unicode/utf16"
	"unicode/utf8"

	"github.com/moli721/hop/backend/forwarder/internal/service"
)

type telegramTransport func(*http.Request) (*http.Response, error)

func (f telegramTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func mockTelegram(t *testing.T, f telegramTransport) {
	t.Helper()
	old := telegramHTTPClient
	telegramHTTPClient = &http.Client{Transport: f, Timeout: time.Second}
	t.Cleanup(func() { telegramHTTPClient = old })
}

func telegramReply(status int, body string) (*http.Response, error) {
	return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body)), Header: make(http.Header)}, nil
}

func telegramOK() (*http.Response, error) { return telegramReply(200, `{"ok":true,"result":{}}`) }

func testBot(t *testing.T, s *Server) service.TelegramBot {
	t.Helper()
	bot, err := s.telegram.current(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	return bot
}

func TestTelegramCallDoesNotLeakToken(t *testing.T) {
	mockTelegram(t, func(r *http.Request) (*http.Response, error) { return nil, errors.New(r.URL.String()) })
	for _, method := range []string{"getUpdates", "deleteWebhook"} { // the second is not one it uses
		err := telegramCall(t.Context(), testBotToken, method, nil, nil)
		if err == nil || strings.Contains(err.Error(), testBotToken) || strings.Contains(err.Error(), "https://") {
			t.Fatalf("unsafe error: %v", err)
		}
	}
}

func TestTelegramBotRejectsGroupsAndStrangers(t *testing.T) {
	s := newTelegramServer(t)
	mockTelegram(t, func(r *http.Request) (*http.Response, error) {
		t.Errorf("answered: %s", r.URL.Path)
		return telegramOK()
	})
	for _, m := range []telegramBotMessage{
		{From: telegramBotUser{ID: 42}, Chat: telegramBotChat{ID: -1, Type: "group"}},
		{From: telegramBotUser{ID: 43}, Chat: telegramBotChat{ID: 43, Type: "private"}},
		{From: telegramBotUser{ID: 42}, Chat: telegramBotChat{ID: 43, Type: "private"}},
		{From: telegramBotUser{ID: 42, IsBot: true}, Chat: telegramBotChat{ID: 42, Type: "private"}},
	} {
		m.Text = "/start"
		s.processTelegramUpdate(t.Context(), testBot(t, s), telegramUpdate{Message: &m})
		s.processTelegramUpdate(t.Context(), testBot(t, s), telegramUpdate{Callback: &telegramBotCallback{ID: "1", From: m.From, Message: &m, Data: "routes"}})
	}
	s.processTelegramUpdate(t.Context(), testBot(t, s), telegramUpdate{})
}

// The bot belongs to Hop's alerts. Until the admin turns commands on, and in a
// group for good, its messages are somebody else's to read.
func TestTelegramReadsNothingUntilTurnedOn(t *testing.T) {
	for _, chat := range []string{"42", "-42", "@channel"} {
		s, st := newTestServer(t)
		setTelegram(t, st, true, chat)
		setTelegramControl(t, s.svc, chat != "42")
		mockTelegram(t, func(r *http.Request) (*http.Response, error) {
			t.Errorf("%s: called %s", chat, r.URL.Path)
			return telegramOK()
		})
		ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
		s.RunTelegram(ctx)
		cancel()
	}
}

func TestTelegramPollAnswersAndAsksOnlyForNewMessages(t *testing.T) {
	s := newTelegramServer(t)
	ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
	defer cancel()
	var calls []string
	mockTelegram(t, func(r *http.Request) (*http.Response, error) {
		method := r.URL.Path[strings.LastIndex(r.URL.Path, "/")+1:]
		calls = append(calls, method)
		body, _ := io.ReadAll(r.Body)
		if strings.Contains(string(body), testBotToken) {
			t.Error("token in a message")
		}
		if method != "getUpdates" {
			return telegramOK()
		}
		if slices.Contains(calls, "sendMessage") {
			if !strings.Contains(string(body), `"offset":81`) {
				t.Errorf("asks for the same message again: %s", body)
			}
			cancel()
			return telegramReply(200, `{"ok":true,"result":[]}`)
		}
		return telegramReply(200, `{"ok":true,"result":[{"update_id":80,"message":{"from":{"id":42},"chat":{"id":42,"type":"private"},"text":"/start"}}]}`)
	})
	s.RunTelegram(ctx)
	if want := []string{"setMyCommands", "getUpdates", "sendMessage", "getUpdates"}; !slices.Equal(calls, want) {
		t.Fatalf("%v", calls)
	}
}

func TestTelegramMenuHasManagementNavigationAndWebApp(t *testing.T) {
	s := newTelegramServer(t)
	menu := func() string {
		b, err := json.Marshal(s.telegramMenu("routes"))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	if b := menu(); !strings.Contains(b, `"web_app":{"url":"https://panel.example/telegram?tab=routes"}`) || strings.Contains(b, "delete") || strings.Contains(b, "console") {
		t.Fatal(b)
	}
	s.svc.UsePublicURL("http://192.0.2.1:8000") // Telegram opens HTTPS pages only
	if b := menu(); strings.Contains(b, "web_app") || !strings.Contains(b, "routes") {
		t.Fatal(b)
	}
	if telegramPercent(nil, nil) != "未知" || telegramCPUPercent(nil) != "未知" {
		t.Fatal("missing metrics should not be zero")
	}
}

func TestTelegramAlertsCarryNoMenu(t *testing.T) {
	s, st := newTestServer(t)
	var bodies []string
	mockTelegram(t, func(r *http.Request) (*http.Response, error) {
		b, _ := io.ReadAll(r.Body)
		bodies = append(bodies, string(b))
		return telegramOK()
	})
	if err := s.NotifyTelegram(t.Context(), "nobody to tell"); err != nil || len(bodies) != 0 {
		t.Fatal(bodies, err)
	}
	// A group is told, though it cannot command.
	setTelegram(t, st, true, "-100200")
	if err := s.NotifyTelegram(t.Context(), "🔴 机器掉线：HK"); err != nil {
		t.Fatal(err)
	}
	if err := s.sendTelegram(t.Context(), testBot(t, s), "menu", s.telegramMenu("dashboard")); err != nil {
		t.Fatal(err)
	}
	if len(bodies) != 2 || !strings.Contains(bodies[0], `"chat_id":"-100200"`) || strings.Contains(bodies[0], "reply_markup") || !strings.Contains(bodies[1], "inline_keyboard") {
		t.Fatalf("an alert has no buttons, a reply keeps the menu: %q", bodies)
	}
}

func TestTelegramRateLimitRetriesWithPacing(t *testing.T) {
	s := newTelegramServer(t)
	var sends []time.Time
	mockTelegram(t, func(r *http.Request) (*http.Response, error) {
		sends = append(sends, time.Now())
		if len(sends) == 1 {
			return telegramReply(429, `{"ok":false,"description":"secret `+testBotToken+`","parameters":{"retry_after":1}}`)
		}
		return telegramOK()
	})
	if err := s.sendTelegram(t.Context(), testBot(t, s), "test", nil); err != nil {
		t.Fatal(err)
	}
	if len(sends) != 2 || sends[1].Sub(sends[0]) < time.Second {
		t.Fatal("429 retry was not paced", sends)
	}
}

func TestTelegramRetryRevocationAndCancellation(t *testing.T) {
	for _, cancelInstead := range []bool{false, true} {
		t.Run(strconv.FormatBool(cancelInstead), func(t *testing.T) {
			s := newTelegramServer(t)
			calls := 0
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			mockTelegram(t, func(r *http.Request) (*http.Response, error) {
				calls++
				if cancelInstead {
					cancel()
				} else {
					setTelegram(t, s.svc.Store(), true, "43")
				}
				return telegramReply(429, `{"ok":false,"parameters":{"retry_after":1}}`)
			})
			if err := s.sendTelegram(ctx, testBot(t, s), "test", nil); err == nil {
				t.Fatal("revoked or cancelled send succeeded")
			}
			if calls != 1 {
				t.Fatal("retried after revocation/cancellation", calls)
			}
		})
	}
}

func TestTelegramRateLimitIsBoundedAndSanitized(t *testing.T) {
	for _, body := range []string{`{"description":"123:sample-token","parameters":{"retry_after":999999999}}`, `{"description":"123:sample-token","parameters":{"retry_after":-1}}`, `invalid 123:sample-token`} {
		mockTelegram(t, func(r *http.Request) (*http.Response, error) { return telegramReply(429, body) })
		err := telegramCall(t.Context(), testBotToken, "sendMessage", nil, nil)
		var limited *telegramRateLimitError
		if !errors.As(err, &limited) || limited.RetryAfter != 0 || strings.Contains(err.Error(), "sample-token") {
			t.Fatalf("unsafe rate-limit error: %v", err)
		}
	}
}

func TestTelegramLongNamesAndUTF16MessageBound(t *testing.T) {
	name := strings.Repeat("长名称😀\n\t", 1500)
	shown := telegramDisplayName(name)
	if len([]rune(shown)) > 80 || strings.ContainsAny(shown, "\n\t") {
		t.Fatal("unbounded or multiline display name")
	}
	text := telegramMessageText(strings.Repeat(name, 15))
	if len(utf16.Encode([]rune(text))) > 4096 || !utf8.ValidString(text) || !strings.Contains(text, "更多内容") {
		t.Fatal("message exceeds Telegram limit or invalid UTF8")
	}
	if telegramMessageText("正常😀") != "正常😀" {
		t.Fatal("short message changed")
	}
}

// recordTelegram accepts everything and passes on the texts sent.
func recordTelegram(sent chan<- string) telegramTransport {
	return func(r *http.Request) (*http.Response, error) {
		var body struct{ Text string }
		if err := json.NewDecoder(r.Body).Decode(&body); err == nil && strings.HasSuffix(r.URL.Path, "/sendMessage") {
			sent <- body.Text
		}
		return telegramOK()
	}
}
