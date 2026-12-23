package service

import (
	"context"
	"encoding/json"
	"strconv"
)

// TelegramBot is the bot Hop's own alerts use, as the admin set it up.
type TelegramBot struct {
	// Token and Chat, where notifications go, are empty without a usable bot.
	Token, Chat string
	// Actor is who may see and change forwarding from Telegram; 0 for nobody.
	// Only a private chat stands for one person, and its id is theirs.
	Actor int64
}

// TelegramBot reads the bot's settings, which Hop may change at any time.
func (s *Service) TelegramBot(ctx context.Context) (TelegramBot, error) {
	raw, ok, err := s.store.Setting(ctx, "alert_config")
	if err != nil || !ok {
		return TelegramBot{}, err
	}
	var cfg struct {
		Telegram struct {
			Enabled bool   `json:"enabled"`
			Token   string `json:"bot_token"`
			Chat    string `json:"chat_id"`
		} `json:"telegram"`
	}
	if err := json.Unmarshal([]byte(raw), &cfg); err != nil {
		return TelegramBot{}, err
	}
	t := cfg.Telegram
	if !t.Enabled || t.Token == "" || t.Chat == "" {
		return TelegramBot{}, nil
	}
	bot := TelegramBot{Token: t.Token, Chat: t.Chat}
	alerts, err := s.AlertSettings(ctx)
	if err != nil {
		return TelegramBot{}, err
	}
	if id, err := strconv.ParseInt(t.Chat, 10, 64); err == nil && id > 0 && alerts.TelegramControl {
		bot.Actor = id
	}
	return bot, nil
}
