package api

import (
	"errors"
	"net/http"
	"strconv"
	"strings"

	"github.com/moli721/hop/backend/forwarder/internal/agentbin"
	"github.com/moli721/hop/backend/forwarder/internal/agenthub"
)

// handleAgentBinary serves the panel's agent build to an installed agent
// that was told to upgrade.
func (s *Server) handleAgentBinary(w http.ResponseWriter, r *http.Request) {
	token, _ := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	bin, err := s.svc.AgentBinaryForToken(r.Context(), trimmed(token), r.URL.Query().Get("arch"))
	switch {
	case errors.Is(err, agenthub.ErrUnknownAgent):
		writeError(w, http.StatusUnauthorized, err.Error())
		return
	case errors.Is(err, agentbin.ErrNotBundled):
		writeError(w, http.StatusNotFound, err.Error())
		return
	case err != nil:
		fail(w, err)
		return
	}
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Content-Length", strconv.Itoa(len(bin)))
	_, _ = w.Write(bin)
}

func (s *Server) handleInstallAgent(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	result, err := s.svc.InstallAgent(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "node.install_agent", idText(id), result.PanelURL)
	writeJSON(w, http.StatusOK, result)
}

func (s *Server) handleRemoveAgent(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	if err := s.svc.RemoveAgent(r.Context(), id); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "node.remove_agent", idText(id), "")
	w.WriteHeader(http.StatusNoContent)
}

func (s *Server) handleListAgents(w http.ResponseWriter, r *http.Request) {
	agents, err := s.svc.NodeAgents(r.Context())
	answer(w, agents, err)
}
