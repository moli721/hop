package api

import (
	"bytes"
	"encoding/base64"
	"fmt"
	"image/png"
	"net/http"
	"strconv"
	"time"

	"github.com/boombuler/barcode"
	"github.com/boombuler/barcode/qr"

	"github.com/moli721/hop/backend/forwarder/internal/service"
)

func (s *Server) handleScanSingBox(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	discovered, err := s.svc.ScanSingBox(r.Context(), id)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.scan", idText(id), "read-only discovery")
	writeJSON(w, http.StatusOK, discovered)
}

func (s *Server) handleListSingBoxUsers(w http.ResponseWriter, r *http.Request) {
	users, err := s.svc.ListSingBoxUsers(r.Context())
	answer(w, users, err)
}

func (s *Server) handleCreateSingBoxUser(w http.ResponseWriter, r *http.Request) {
	var in service.SingBoxUserInput
	if !readBody(w, r, &in) {
		return
	}
	u, err := s.svc.CreateSingBoxUser(r.Context(), in)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.create", idText(u.ID), u.Name)
	shown, err := s.svc.SingBoxUser(r.Context(), u.ID)
	if err != nil {
		fail(w, err)
		return
	}
	writeJSON(w, http.StatusCreated, shown)
}

func (s *Server) handleSingBoxBatch(w http.ResponseWriter, r *http.Request) {
	var in service.SingBoxBatch
	if !readBody(w, r, &in) {
		return
	}
	result, err := s.svc.BatchSingBoxUsers(r.Context(), in)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.batch_"+result.Action, fmt.Sprint(result.Succeeded),
		fmt.Sprintf("成功 %d，跳过 %d，失败 %d", result.SucceededCount, result.SkippedCount, result.FailedCount))
	writeJSON(w, http.StatusOK, result)
}

func (s *Server) handleUpdateSingBoxUser(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var req service.SingBoxUserUpdate
	if !readBody(w, r, &req) {
		return
	}
	if err := s.svc.UpdateSingBoxUser(r.Context(), id, req); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.update", idText(id), req.Name)
	writeOK(w)
}

func (s *Server) handleChangeSingBoxPort(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var req struct {
		Port int `json:"port"`
	}
	if !readBody(w, r, &req) {
		return
	}
	move, err := s.svc.ChangeSingBoxPort(r.Context(), id, req.Port)
	if err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.port", idText(id), fmt.Sprintf("端口改为 %d", move.Port))
	writeJSON(w, http.StatusOK, move)
}

func (s *Server) handleStartSingBoxUser(w http.ResponseWriter, r *http.Request) {
	s.handleSetSingBoxEnabled(w, r, true)
}

func (s *Server) handleStopSingBoxUser(w http.ResponseWriter, r *http.Request) {
	s.handleSetSingBoxEnabled(w, r, false)
}

func (s *Server) handleSetSingBoxEnabled(w http.ResponseWriter, r *http.Request, enabled bool) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	if err := s.svc.SetSingBoxEnabled(r.Context(), id, enabled); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.set_enabled", idText(id), strconv.FormatBool(enabled))
	writeJSON(w, http.StatusOK, map[string]bool{"enabled": enabled})
}

type singBoxTopUpRequest struct {
	Bytes int64 `json:"bytes"`
}

func (s *Server) handleTopUpSingBoxUser(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var req singBoxTopUpRequest
	if !readBody(w, r, &req) {
		return
	}
	if err := s.svc.AddSingBoxTopUp(r.Context(), id, req.Bytes); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.top_up", idText(id), strconv.FormatInt(req.Bytes, 10))
	writeOK(w)
}

func (s *Server) handleReduceSingBoxQuota(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var req singBoxTopUpRequest
	if !readBody(w, r, &req) {
		return
	}
	if err := s.svc.ReduceSingBoxQuota(r.Context(), id, req.Bytes); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.reduce_quota", idText(id), strconv.FormatInt(req.Bytes, 10))
	writeOK(w)
}

func (s *Server) handleResetSingBoxUser(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	if err := s.svc.ResetSingBoxUsage(r.Context(), id); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.reset_usage", idText(id), "")
	writeOK(w)
}

func (s *Server) handleExtendSingBoxExpiry(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var req struct {
		ExpiresAt time.Time `json:"expires_at"`
	}
	if !readBody(w, r, &req) {
		return
	}
	if err := s.svc.SetSingBoxExpiry(r.Context(), id, req.ExpiresAt); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.expiry_set", idText(id), req.ExpiresAt.UTC().Format(time.RFC3339))
	writeOK(w)
}

func (s *Server) handleAdoptSingBoxUser(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	var req struct {
		Bytes int64 `json:"bytes"`
	}
	if !readBody(w, r, &req) {
		return
	}
	if err := s.svc.AdoptSingBoxUser(r.Context(), id, req.Bytes); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.adopt", idText(id), "external fragment migrated to an isolated service")
	writeOK(w)
}

func (s *Server) handleExportSingBoxUser(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	export, err := s.svc.ExportSingBoxUser(r.Context(), id, r.URL.Query().Get("address_family"))
	if err != nil {
		fail(w, err)
		return
	}
	if link, ok := export["link"].(string); ok && link != "" {
		if qrURL, err := qrDataURL(link); err == nil {
			export["qr_data_url"] = qrURL
		} else {
			export["qr_error"] = "二维码生成失败，请复制节点链接或客户端配置导入"
		}
	}
	s.audit(r, "singbox.export", idText(id), "credentials exported")
	writeJSON(w, http.StatusOK, export)
}

func qrDataURL(value string) (string, error) {
	code, err := qr.Encode(value, qr.M, qr.Auto)
	if err != nil {
		return "", err
	}
	code, err = barcode.Scale(code, 256, 256)
	if err != nil {
		return "", err
	}
	var out bytes.Buffer
	if err := png.Encode(&out, code); err != nil {
		return "", err
	}
	return "data:image/png;base64," + base64.StdEncoding.EncodeToString(out.Bytes()), nil
}

func (s *Server) handleDeleteSingBoxUser(w http.ResponseWriter, r *http.Request) {
	id, ok := pathID(w, r)
	if !ok {
		return
	}
	if err := s.svc.DeleteSingBoxUser(r.Context(), id); err != nil {
		fail(w, err)
		return
	}
	s.audit(r, "singbox.delete", idText(id), "")
	writeOK(w)
}
