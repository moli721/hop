package api

import (
	"context"
	"net/http"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/service"
)

// enrollAgentWait bounds putting the agent on a machine that just enrolled.
const enrollAgentWait = 30 * time.Second

func (s *Server) handleEnrollTicket(w http.ResponseWriter, r *http.Request) {
	var req service.EnrollRequest
	if !readBody(w, r, &req) {
		return
	}
	ticket, err := s.svc.CreateEnrollTicket(r.Context(), req)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "enroll.ticket", idText(req.NodeID), req.Host)
	writeJSON(w, http.StatusCreated, ticket)
}

// handleEnrollKey hands the installer the public key it should authorise.
func (s *Server) handleEnrollKey(w http.ResponseWriter, r *http.Request) {
	key, err := s.svc.AuthorizedKeyForToken(r.Context(), r.URL.Query().Get("token"))
	if err != nil {
		writeError(w, http.StatusForbidden, err.Error())
		return
	}
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	_, _ = w.Write([]byte(key + "\n"))
}

// handleEnrollRealm serves the pinned realm build to an enrolling node, so a
// machine with poor GitHub connectivity never has to reach it.
func (s *Server) handleEnrollRealm(w http.ResponseWriter, r *http.Request) {
	arch := r.URL.Query().Get("arch")
	if arch != "amd64" && arch != "arm64" {
		writeError(w, http.StatusBadRequest, "只支持 amd64 和 arm64 的机器")
		return
	}
	bin, err := s.svc.RealmBinaryForToken(r.Context(), r.URL.Query().Get("token"), arch)
	if err != nil {
		fail(w, err)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	_, _ = w.Write(bin)
}

// handleEnrollReport completes an enrollment and reports the verdict back to
// the terminal the operator is sitting at.
func (s *Server) handleEnrollReport(w http.ResponseWriter, r *http.Request) {
	var report service.EnrollReport
	if !readBody(w, r, &report) {
		return
	}
	report.RemoteIP = clientIP(r)
	outcome, err := s.svc.CompleteEnroll(r.Context(), report)
	if err != nil {
		fail(w, err)
		return
	}
	action := "enroll.complete"
	if outcome.Reinstalled {
		// Worth its own action: this path replaced a node's credentials and
		// dropped its pinned host key, which enroll.complete never does.
		action = "enroll.reinstall_complete"
	}
	s.audit(r, action, outcome.Name, outcome.Detail)
	// The installer may disconnect as soon as it has the verdict.
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), enrollAgentWait)
		defer cancel()
		if _, err := s.svc.InstallAgent(ctx, outcome.NodeID); err != nil {
			s.log.Warn("install agent after enrollment", "node_id", outcome.NodeID, "error", err)
		}
	}()
	writeJSON(w, http.StatusOK, outcome)
}
