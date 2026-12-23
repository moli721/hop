package api

import (
	"context"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/service"
)

// Hop waits 110 seconds for a machine to be set up.
const (
	firstProbeWait = 45 * time.Second
	installWait    = 55 * time.Second
)

func (s *Server) handleListNodes(w http.ResponseWriter, r *http.Request) {
	nodes, err := s.svc.Nodes(r.Context())
	answer(w, nodes, err)
}

func (s *Server) handleGetNode(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	node, err := s.svc.Node(r.Context(), id)
	answer(w, node, err)
}

// handleCreateNode turns forwarding on for one of Hop's machines over SSH.
// One that cannot be reached leaves no record behind.
func (s *Server) handleCreateNode(w http.ResponseWriter, r *http.Request) {
	var req struct {
		ID int64 `json:"id"`
		service.NodeInput
		InstallAgent bool   `json:"install_agent"`
		ProbeCommand string `json:"probe_command"`
	}
	if !readBody(w, r, &req) {
		return
	}
	ctx := r.Context()
	node, err := s.svc.CreateNode(ctx, req.ID, req.NodeInput)
	if err != nil {
		fail(w, err)
		return
	}
	probeCtx, cancel := context.WithTimeout(ctx, firstProbeWait)
	defer cancel()
	probe, err := s.svc.ProbeNode(probeCtx, node.ID)
	if err != nil {
		message := err.Error()
		if cleanupErr := s.svc.Store().DeleteNode(context.WithoutCancel(ctx), node.ID); cleanupErr != nil {
			message += "；转发记录也没能删掉：" + cleanupErr.Error()
		}
		writeError(w, http.StatusBadGateway, message)
		return
	}
	s.audit(r, "node.create", node.Name, node.Addr())

	installCtx, cancel := context.WithTimeout(ctx, installWait)
	defer cancel()
	var agentErr, monitorErr error
	var wg sync.WaitGroup
	if req.InstallAgent {
		wg.Go(func() { _, agentErr = s.svc.InstallAgent(installCtx, node.ID) })
	}
	installsProbe := strings.TrimSpace(req.ProbeCommand) != ""
	if installsProbe {
		wg.Go(func() { _, monitorErr = s.svc.RunNodeCommand(installCtx, node.ID, req.ProbeCommand) })
	}
	wg.Wait()
	var warnings []string
	if agentErr != nil {
		warnings = append(warnings, "转发程序没有装好："+agentErr.Error())
	}
	if monitorErr != nil {
		warnings = append(warnings, "监控探针没有装好："+monitorErr.Error())
	}

	// The probe recorded what it found out about the machine.
	shown, err := s.svc.Node(ctx, node.ID)
	if err != nil {
		fail(w, err)
		return
	}
	result := map[string]any{"node": shown, "probe": probe, "probe_installed": installsProbe && monitorErr == nil}
	if len(warnings) > 0 {
		result["warning"] = strings.Join(warnings, "；")
	}
	writeJSON(w, http.StatusCreated, result)
}

// handleUpdateNode changes connection settings. What the request leaves out
// stays as it is; an explicit null removes the jump host.
func (s *Server) handleUpdateNode(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	node, err := s.svc.Store().NodeByID(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	in := service.NodeInput{
		Host: node.Host, SSHPort: node.SSHPort, SSHUser: node.SSHUser,
		ViaNodeID: node.ViaNodeID, SkipUDP: node.SkipUDPProbe, IPv6Entry: node.IPv6Entry,
		PortStart: node.PortStart, PortEnd: node.PortEnd,
	}
	if !readBody(w, r, &in) {
		return
	}
	if node, err = s.svc.UpdateNode(r.Context(), id, in); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "node.update", node.Name, node.Addr())
	shown, err := s.svc.Node(r.Context(), id)
	answer(w, shown, err)
}

func (s *Server) handleDeleteNode(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	force := r.URL.Query().Get("force") == "1"
	if err := s.svc.DeleteNode(r.Context(), id, force); err != nil {
		fail(w, err)
		return
	}
	detail := ""
	if force {
		detail = "panel record only"
	}
	s.audit(r, "node.delete", idText(id), detail)
	writeOK(w)
}

func (s *Server) handleProbeNode(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	result, err := s.svc.ProbeNode(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "node.probe", idText(id), result.Facts.OSID+"/"+string(result.Facts.InitSystem))
	writeJSON(w, http.StatusOK, result)
}

func (s *Server) handleInstallRealm(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	version, err := s.svc.InstallRealm(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "node.install_realm", idText(id), "realm "+version)
	writeJSON(w, http.StatusOK, map[string]string{"realm_version": version})
}

// handleExec runs one command for an assistant. Hop has checked the command.
func (s *Server) handleExec(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var in service.ExecInput
	if !readBody(w, r, &in) {
		return
	}
	result, err := s.svc.Exec(r.Context(), id, in)
	if err != nil {
		fail(w, err)
		return
	}
	writeJSON(w, http.StatusOK, result)
}
