package api

import (
	"context"
	"net/http"

	"github.com/moli721/hop/backend/forwarder/internal/service"
)

// handleAlertSettings returns the notification choices, and whether there is
// a bot to deliver them.
func (s *Server) handleAlertSettings(w http.ResponseWriter, r *http.Request) {
	cfg, err := s.svc.AlertSettings(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "读取通知设置失败")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"settings": cfg, "telegram_ready": s.telegramReady(r.Context())})
}

func (s *Server) handleSaveAlertSettings(w http.ResponseWriter, r *http.Request) {
	var cfg service.AlertSettings
	if !readBody(w, r, &cfg) {
		return
	}
	if err := s.svc.SetAlertSettings(r.Context(), cfg); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "alerts.settings", "通知", "")
	s.handleAlertSettings(w, r)
}

func (s *Server) handleTestAlert(w http.ResponseWriter, r *http.Request) {
	if !s.telegramReady(r.Context()) {
		writeError(w, http.StatusConflict, "还没有启用 Telegram 机器人，请先在告警设置里填好")
		return
	}
	if err := s.NotifyTelegram(r.Context(), "🔔 测试消息：Hop 的转发提醒会发到这里"); err != nil {
		writeError(w, http.StatusBadGateway, "发送失败："+err.Error())
		return
	}
	writeOK(w)
}

func (s *Server) telegramReady(ctx context.Context) bool {
	bot, err := s.svc.TelegramBot(ctx)
	return err == nil && bot.Token != ""
}
