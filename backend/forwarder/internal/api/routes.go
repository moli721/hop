package api

import (
	"errors"
	"net/http"
	"regexp"
	"strconv"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

func (s *Server) handleListRoutes(w http.ResponseWriter, r *http.Request) {
	routes, err := s.svc.Routes(r.Context())
	answer(w, routes, err)
}

func (s *Server) handleGetRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	route, err := s.svc.Route(r.Context(), id)
	answer(w, route, err)
}

func (s *Server) handleCreateRoute(w http.ResponseWriter, r *http.Request) {
	var in service.RouteInput
	if !readBody(w, r, &in) {
		return
	}
	route, queued, err := s.svc.CreateRoute(r.Context(), in)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "route.create", route.Name, route.Target)
	writeSavedRoute(w, http.StatusCreated, route, queued)
}

func (s *Server) handleUpdateRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var in service.RouteInput
	if !readBody(w, r, &in) {
		return
	}
	route, queued, err := s.svc.UpdateRoute(r.Context(), id, in)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "route.update", route.Name, route.Target)
	writeSavedRoute(w, http.StatusOK, route, queued)
}

// writeSavedRoute also says whether the route is being deployed now.
func writeSavedRoute(w http.ResponseWriter, status int, route *model.Route, queued bool) {
	state := "skipped"
	if queued {
		state = "queued"
	}
	w.Header().Set("X-Hop-Auto-Apply", state)
	writeJSON(w, status, route)
}

var eventNumber = regexp.MustCompile(`^[0-9]{1,12}$`)

func (s *Server) handleRouteWork(w http.ResponseWriter, r *http.Request) {
	since := int64(0)
	if text := r.URL.Query().Get("since"); text != "" {
		if !eventNumber.MatchString(text) {
			writeError(w, http.StatusBadRequest, "since 参数无效")
			return
		}
		since, _ = strconv.ParseInt(text, 10, 64)
	}
	writeJSON(w, http.StatusOK, s.svc.RouteWork(since))
}

func (s *Server) handleReorderRoutes(w http.ResponseWriter, r *http.Request) {
	var in struct {
		IDs []int64 `json:"ids"`
	}
	if !readBody(w, r, &in) {
		return
	}
	if in.IDs == nil {
		fail(w, store.ErrInvalidOrder)
		return
	}
	if err := s.svc.ReorderRoutes(r.Context(), in.IDs); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "routes.reorder", "", "")
	writeOK(w)
}

// handleDeleteRoute answers at once. The machines are cleaned up afterwards;
// what could not be cleaned up gets an audit entry of its own.
func (s *Server) handleDeleteRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	err := s.svc.DeleteRoute(r.Context(), id, func(leftovers string) {
		s.audit(r, "route.delete_leftovers", idText(id), leftovers)
	})
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "route.delete", idText(id), "")
	writeJSON(w, http.StatusOK, map[string]any{"ok": true, "leftovers": []service.RouteLeftover{}})
}

func (s *Server) handleApplyRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	result, err := s.svc.ApplyRoute(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	status, summary := http.StatusOK, "applied successfully"
	if result.Failed() {
		status, summary = http.StatusMultiStatus, "completed with errors"
	}
	s.audit(r, "route.apply", result.RouteName, summary)
	writeJSON(w, status, result)
}

func (s *Server) handleVerifyRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	report, err := s.svc.VerifyRoute(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	summary := "payload delivery not proven"
	if report.Proven {
		summary = "payload delivery proven by packet capture"
	}
	s.audit(r, "route.verify", report.RouteName, summary)
	writeJSON(w, http.StatusOK, report)
}

func (s *Server) handleStopRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	if err := s.svc.StopRoute(r.Context(), id); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "route.stop", idText(id), "")
	writeOK(w)
}

// handleStartRoute brings a stopped route back. A route that could not be
// brought up on every hop stays stopped, and the per-hop result comes back
// with started false so the operator can see which machine refused.
func (s *Server) handleStartRoute(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	result, err := s.svc.StartRoute(r.Context(), id)
	switch {
	case errors.Is(err, service.ErrRouteDeploy) && !errors.Is(err, service.ErrRouteQuota) && result != nil:
		s.audit(r, "route.start", result.RouteName, "not started: deploy incomplete")
	case err != nil:
		fail(w, err)
		return
	default:
		s.audit(r, "route.start", result.RouteName, "started")
	}
	writeJSON(w, http.StatusOK, map[string]any{"started": err == nil, "result": result})
}

func (s *Server) handleStatus(w http.ResponseWriter, r *http.Request) {
	statuses, err := s.svc.RouteStatuses(r.Context())
	answer(w, statuses, err)
}

// handleTraffic reports cumulative totals keyed by route id.
//
// Routes absent from the response have never been sampled. That is not the
// same as having carried nothing, so the client must render them as unknown.
func (s *Server) handleTraffic(w http.ResponseWriter, r *http.Request) {
	traffic, err := s.svc.RouteTraffic(r.Context())
	answer(w, traffic, err)
}

// handleDailyTotals reports the whole fleet's traffic per day over a window.
func (s *Server) handleDailyTotals(w http.ResponseWriter, r *http.Request) {
	totals, err := s.svc.DailyTotals(r.Context(), queryInt(r, "days"))
	answer(w, totals, err)
}

func (s *Server) handleRouteTraffic(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	daily, err := s.svc.DailyTraffic(r.Context(), id, queryInt(r, "days"))
	answer(w, daily, err)
}

// handleQuotas reports period usage for every capped route.
func (s *Server) handleQuotas(w http.ResponseWriter, r *http.Request) {
	states, err := s.svc.QuotaStates(r.Context())
	answer(w, states, err)
}

// handleMetrics reports each node's latest resource snapshot, keyed by node id.
//
// Nodes absent from the response have never been collected, and individual
// fields may be null on nodes that could not produce them. Neither is a zero.
func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	metrics, err := s.svc.NodeMetrics(r.Context())
	answer(w, metrics, err)
}

// handleOnlineIPs lists the addresses recently connected to each route entry
// and sing-box node.
func (s *Server) handleOnlineIPs(w http.ResponseWriter, r *http.Request) {
	online, err := s.svc.OnlineIPs(r.Context())
	answer(w, online, err)
}

func (s *Server) handleAudit(w http.ResponseWriter, r *http.Request) {
	entries, err := s.svc.Store().ListAudit(r.Context(), queryInt(r, "limit"))
	answer(w, entries, err)
}

// queryInt is 0 for a missing or malformed number.
func queryInt(r *http.Request, name string) int {
	n, _ := strconv.Atoi(r.URL.Query().Get(name))
	return n
}
