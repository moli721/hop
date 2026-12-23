// Package api is what Hop's web server and the machines talk to: JSON under
// /api and subscriptions under /sub.
//
// The server only listens on Hop's own socket. Hop checks the admin's session
// and passes on who is asking and from where; machines, subscriptions and the
// Telegram page are checked here.
package api

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/go-chi/chi/v5/middleware"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/singbox"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

// auditWriteTimeout bounds an audit write that has outlived its request.
const auditWriteTimeout = 5 * time.Second

type contextKey string

const actorKey contextKey = "actor"

// Server wires the API handlers together.
type Server struct {
	svc      *service.Service
	log      *slog.Logger
	limiter  *rateLimiter
	telegram *telegramState
}

func NewServer(svc *service.Service, logger *slog.Logger) *Server {
	return &Server{svc: svc, log: logger, limiter: newRateLimiter(10, time.Minute), telegram: newTelegramState(svc)}
}

// Handler builds the HTTP routes.
func (s *Server) Handler() http.Handler {
	r := chi.NewRouter()
	r.Use(middleware.Recoverer)
	// chi answers these with an empty body by default, which leaves an API
	// client staring at a bare status code.
	r.NotFound(func(w http.ResponseWriter, _ *http.Request) {
		writeError(w, http.StatusNotFound, "页面或接口不存在")
	})
	r.MethodNotAllowed(func(w http.ResponseWriter, _ *http.Request) {
		writeError(w, http.StatusMethodNotAllowed, "这个接口不支持这种操作")
	})
	r.Get("/healthz", func(w http.ResponseWriter, _ *http.Request) { writeJSON(w, http.StatusOK, map[string]bool{"ok": true}) })

	r.Group(func(r chi.Router) {
		r.Use(noStore)
		r.With(s.rateLimit).Get("/sub/{token}", s.handleSubscriptionDownload)
		r.Route("/api", func(r chi.Router) {
			// The installer authenticates with its one-shot enrollment token,
			// since it runs on a bare machine.
			r.With(s.rateLimit).Get("/enroll/key", s.handleEnrollKey)
			r.With(s.rateLimit).Get("/enroll/realm", s.handleEnrollRealm)
			r.With(s.rateLimit).Post("/enroll/report", s.handleEnrollReport)
			r.Get("/agent/ws", s.svc.ServeAgent)
			r.Get("/agent/binary", s.handleAgentBinary)

			r.Route("/telegram", func(r chi.Router) {
				r.With(s.rateLimit).Post("/auth", s.handleTelegramAuth)
				r.Group(func(r chi.Router) {
					r.Use(s.requireTelegram)
					s.registerShared(r)
				})
			})
			r.Group(func(r chi.Router) {
				r.Use(requireActor)
				s.registerShared(r)
				s.registerAdmin(r)
			})
		})
	})
	return r
}

// registerShared adds what the admin and the Telegram page may both do. What
// is not listed here is out of reach from Telegram.
func (s *Server) registerShared(r chi.Router) {
	r.Get("/nodes", s.handleListNodes)
	r.Get("/nodes/{id}", s.handleGetNode)
	r.Put("/nodes/{id}", s.handleUpdateNode)
	r.Post("/nodes/{id}/probe", s.handleProbeNode)
	r.Post("/nodes/{id}/realm", s.handleInstallRealm)
	r.Post("/nodes/{id}/agent", s.handleInstallAgent)
	r.Delete("/nodes/{id}/agent", s.handleRemoveAgent)
	r.Get("/nodes/{id}/singbox/scan", s.handleScanSingBox)
	r.Get("/agents", s.handleListAgents)

	r.Get("/routes", s.handleListRoutes)
	r.Post("/routes", s.handleCreateRoute)
	r.Put("/routes/order", s.handleReorderRoutes)
	r.Get("/routes/state", s.handleRouteWork)
	r.Get("/routes/{id}", s.handleGetRoute)
	r.Put("/routes/{id}", s.handleUpdateRoute)
	r.Delete("/routes/{id}", s.handleDeleteRoute)
	r.Post("/routes/{id}/apply", s.handleApplyRoute)
	r.Post("/routes/{id}/verify", s.handleVerifyRoute)
	r.Post("/routes/{id}/stop", s.handleStopRoute)
	r.Post("/routes/{id}/start", s.handleStartRoute)
	r.Get("/routes/{id}/traffic", s.handleRouteTraffic)

	r.Get("/status", s.handleStatus)
	r.Get("/traffic", s.handleTraffic)
	r.Get("/traffic/daily", s.handleDailyTotals)
	r.Get("/quotas", s.handleQuotas)
	r.Get("/metrics", s.handleMetrics)
	r.Get("/online-ips", s.handleOnlineIPs)

	r.Get("/singbox/users", s.handleListSingBoxUsers)
	r.Post("/singbox/users", s.handleCreateSingBoxUser)
	r.Post("/singbox/batch", s.handleSingBoxBatch)
	r.Put("/singbox/users/{id}", s.handleUpdateSingBoxUser)
	r.Delete("/singbox/users/{id}", s.handleDeleteSingBoxUser)
	r.Put("/singbox/users/{id}/port", s.handleChangeSingBoxPort)
	r.Post("/singbox/users/{id}/start", s.handleStartSingBoxUser)
	r.Post("/singbox/users/{id}/stop", s.handleStopSingBoxUser)
	r.Post("/singbox/users/{id}/top-up", s.handleTopUpSingBoxUser)
	r.Post("/singbox/users/{id}/reduce", s.handleReduceSingBoxQuota)
	r.Post("/singbox/users/{id}/reset", s.handleResetSingBoxUser)
	r.Post("/singbox/users/{id}/expiry", s.handleExtendSingBoxExpiry)
	r.Post("/singbox/users/{id}/adopt", s.handleAdoptSingBoxUser)
	r.Get("/singbox/users/{id}/export", s.handleExportSingBoxUser)

	// Deleting a proxy node says which subscriptions lose it.
	r.Get("/subscriptions", s.handleListSubscriptions)
}

// registerAdmin adds what only Hop's admin may do.
func (s *Server) registerAdmin(r chi.Router) {
	r.Post("/nodes", s.handleCreateNode)
	r.Delete("/nodes/{id}", s.handleDeleteNode)
	r.Post("/nodes/{id}/exec", s.handleExec)
	r.Post("/enroll/tickets", s.handleEnrollTicket)

	r.Post("/subscriptions", s.handleCreateSubscription)
	r.Get("/subscriptions/candidates", s.handleSubscriptionCandidates)
	r.Patch("/subscriptions/{id}", s.handleUpdateSubscription)
	r.Delete("/subscriptions/{id}", s.handleDeleteSubscription)
	r.Post("/subscriptions/{id}/reset-token", s.handleResetSubscription)
	r.Get("/subscriptions/{id}/link", s.handleSubscriptionLink)
	r.Get("/subscriptions/{id}/preview", s.handleSubscriptionPreview)

	r.Get("/events", s.handleEvents)
	r.Get("/audit", s.handleAudit)
	r.Get("/traffic-audit", s.handleTrafficAudit)
	r.Get("/alerts/settings", s.handleAlertSettings)
	r.Put("/alerts/settings", s.handleSaveAlertSettings)
	r.Post("/alerts/test", s.handleTestAlert)

	r.Get("/nodes/{id}/console", s.handleConsole)
	r.Get("/console/commands", s.handleListConsoleCommands)
	r.Post("/console/commands", s.handleCreateConsoleCommand)
	r.Delete("/console/commands/{id}", s.handleDeleteConsoleCommand)
}

func noStore(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		next.ServeHTTP(w, r)
	})
}

// requireActor lets in what Hop passes on for somebody it has checked.
func requireActor(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		actor := r.Header.Get("X-Hop-Actor")
		if actor == "" {
			writeError(w, http.StatusUnauthorized, "请先登录后台")
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), actorKey, actor)))
	})
}

// rateLimit throttles unauthenticated endpoints per client address.
func (s *Server) rateLimit(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !s.limiter.allow(clientIP(r)) {
			writeError(w, http.StatusTooManyRequests, "请求太频繁，请稍后再试")
			return
		}
		next.ServeHTTP(w, r)
	})
}

// clientIP is the visitor's address as Hop reports it.
func clientIP(r *http.Request) string { return r.Header.Get("X-Real-IP") }

// rateLimiter is a fixed-window counter keyed by client address.
type rateLimiter struct {
	limit  int
	window time.Duration

	mu      sync.Mutex
	entries map[string]*window
}

type window struct {
	count int
	start time.Time
}

func newRateLimiter(limit int, w time.Duration) *rateLimiter {
	return &rateLimiter{limit: limit, window: w, entries: make(map[string]*window)}
}

func (l *rateLimiter) allow(key string) bool {
	l.mu.Lock()
	defer l.mu.Unlock()

	now := time.Now()
	e, ok := l.entries[key]
	if !ok || now.Sub(e.start) > l.window {
		l.entries[key] = &window{count: 1, start: now}
		l.sweep(now)
		return true
	}
	if e.count >= l.limit {
		return false
	}
	e.count++
	return true
}

// sweep drops expired entries so the map cannot grow without bound under a
// spray of distinct source addresses.
func (l *rateLimiter) sweep(now time.Time) {
	if len(l.entries) < 1024 {
		return
	}
	for k, e := range l.entries {
		if now.Sub(e.start) > l.window {
			delete(l.entries, k)
		}
	}
}

// audit records an operator action, logging rather than failing the request
// when the write itself errors.
func (s *Server) audit(r *http.Request, action, target, detail string) {
	actor, ok := r.Context().Value(actorKey).(string)
	if !ok {
		actor = "anonymous"
	}
	s.appendAudit(r.Context(), &model.AuditLog{Actor: actor, Action: action, Target: target, Detail: detail, IP: clientIP(r)})
}

func (s *Server) appendAudit(ctx context.Context, entry *model.AuditLog) {
	// Audit is called after the action has taken effect, so tying the write to
	// the request context gets the ordering exactly backwards: the client
	// disconnecting erases the record of something that already happened, and
	// the slow requests most likely to be abandoned are the ones worth
	// recording. Detach, but keep a deadline so a stuck write cannot pile up.
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), auditWriteTimeout)
	defer cancel()

	if err := s.svc.Store().AppendAudit(ctx, entry); err != nil {
		s.log.Error("append audit log", "action", entry.Action, "error", err)
	}
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	// The status line is already sent, so there is nothing left to do about an
	// error.
	_ = json.NewEncoder(w).Encode(payload)
}

func writeOK(w http.ResponseWriter) { writeJSON(w, http.StatusOK, map[string]bool{"ok": true}) }

func writeError(w http.ResponseWriter, status int, msg string) {
	writeJSON(w, status, map[string]string{"error": msg})
}

// writeErrorCode adds a code the caller acts on, for an error it offers a way
// out of rather than only shows.
func writeErrorCode(w http.ResponseWriter, status int, code, msg string) {
	writeJSON(w, status, map[string]string{"error": msg, "code": code})
}

// fail answers with the status a domain error stands for, and otherwise
// blames the request.
func fail(w http.ResponseWriter, err error) { failOr(w, err, http.StatusBadRequest) }

func failOr(w http.ResponseWriter, err error, status int) {
	switch {
	case errors.Is(err, service.ErrNodeInUse):
		writeErrorCode(w, http.StatusConflict, "node_in_use", err.Error())
	case errors.Is(err, service.ErrNodeUnreachable):
		writeErrorCode(w, http.StatusConflict, "node_unreachable", err.Error())
	case errors.Is(err, store.ErrNotFound):
		writeError(w, http.StatusNotFound, "没有找到，可能已经删除了")
	case errors.Is(err, service.ErrRouteDeleted):
		writeError(w, http.StatusNotFound, err.Error())
	case errors.Is(err, store.ErrConflict), errors.Is(err, service.ErrRouteStopped), errors.Is(err, service.ErrRouteQuota):
		writeError(w, http.StatusConflict, err.Error())
	case errors.Is(err, service.ErrMachineBusy), errors.Is(err, service.ErrStopping):
		writeError(w, http.StatusGatewayTimeout, err.Error())
	case errors.Is(err, singbox.ErrClientExport):
		writeError(w, http.StatusUnprocessableEntity, err.Error())
	default:
		writeError(w, status, err.Error())
	}
}

// answer sends what a read returned.
func answer(w http.ResponseWriter, payload any, err error) {
	if err != nil {
		failOr(w, err, http.StatusInternalServerError)
		return
	}
	writeJSON(w, http.StatusOK, payload)
}

func decodeJSON(r *http.Request, dst any) error {
	dec := json.NewDecoder(http.MaxBytesReader(nil, r.Body, 1<<20))
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		return errors.New("请求内容无法识别：" + err.Error())
	}
	return nil
}

// readBody decodes the request into dst, or answers with what is wrong.
func readBody(w http.ResponseWriter, r *http.Request, dst any) bool {
	if err := decodeJSON(r, dst); err != nil {
		writeError(w, http.StatusBadRequest, err.Error())
		return false
	}
	return true
}

func pathID(w http.ResponseWriter, r *http.Request) (int64, bool) {
	id, err := strconv.ParseInt(chi.URLParam(r, "id"), 10, 64)
	if err != nil || id <= 0 {
		writeError(w, http.StatusBadRequest, "编号无效")
		return 0, false
	}
	return id, true
}

func idText(id int64) string { return strconv.FormatInt(id, 10) }

func trimmed(s string) string { return strings.TrimSpace(s) }
