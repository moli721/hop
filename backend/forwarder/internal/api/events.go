package api

import (
	"encoding/json"
	"fmt"
	"net/http"
	"time"
)

const (
	// eventsHeartbeat keeps proxies from closing a quiet stream (Cloudflare
	// gives up after 100 seconds).
	eventsHeartbeat = 20 * time.Second
	// eventsMinGap batches changes: nineteen agents report every three
	// seconds, and a page needs one update a second, not one per report.
	eventsMinGap = time.Second
)

// handleEvents streams what changed to an open page as server-sent events:
// "metrics" carries agents' new readings keyed by node, "audit" says the
// traffic audit list changed and "online" that the online addresses did. Hop
// ends the stream when the session does. Pages keep a slow poll as well, so a
// stream that cannot be held open only makes them less prompt.
func (s *Server) handleEvents(w http.ResponseWriter, r *http.Request) {
	rc := http.NewResponseController(w)
	// The server's write timeout is sized for long requests, not for a
	// stream that stays open as long as the page does. A writer without
	// deadlines (tests' recorders) has no timeout to lift.
	_ = rc.SetWriteDeadline(time.Time{})

	h := w.Header()
	h.Set("Content-Type", "text/event-stream")
	h.Set("X-Accel-Buffering", "no")
	w.WriteHeader(http.StatusOK)

	send := func(event string, data any) error {
		body, err := json.Marshal(data)
		if err != nil {
			return err
		}
		if _, err := fmt.Fprintf(w, "event: %s\ndata: %s\n\n", event, body); err != nil {
			return err
		}
		return rc.Flush()
	}
	comment := func(text string) error {
		if _, err := fmt.Fprintf(w, ": %s\n\n", text); err != nil {
			return err
		}
		return rc.Flush()
	}
	if comment("connected") != nil {
		return
	}

	sub := s.svc.SubscribeEvents()
	defer sub.Close()
	heartbeat := time.NewTicker(eventsHeartbeat)
	defer heartbeat.Stop()
	var last time.Time
	ctx := r.Context()
	for {
		select {
		case <-ctx.Done():
			return
		case <-heartbeat.C:
			if comment("ping") != nil {
				return
			}
		case <-sub.Ready():
			if wait := eventsMinGap - time.Since(last); wait > 0 {
				select {
				case <-ctx.Done():
					return
				case <-time.After(wait):
				}
			}
			last = time.Now()
			batch := sub.Take()
			if len(batch.Metrics) > 0 && send("metrics", batch.Metrics) != nil {
				return
			}
			if batch.Audit && send("audit", struct{}{}) != nil {
				return
			}
			if batch.Online && send("online", struct{}{}) != nil {
				return
			}
		}
	}
}
