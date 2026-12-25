// Package watcher keeps deployed state converging on desired state.
//
// Nodes go offline, hosts reboot, and someone eventually edits a config by
// hand. A periodic reconcile catches all three without an agent running on
// the nodes.
package watcher

import (
	"context"
	"log/slog"
	"sync"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

// Watcher runs background maintenance.
type Watcher struct {
	svc      *service.Service
	store    *store.Store
	log      *slog.Logger
	interval time.Duration
	sample   time.Duration
	traffic  time.Duration
	notify   Notifier

	// collecting holds the machines whose proxy nodes are being read.
	collecting sync.Map
}

// Notifier delivers an alert to the operator.
type Notifier func(ctx context.Context, text string) error

// Config configures the watcher.
type Config struct {
	Service *service.Service
	Store   *store.Store
	Logger  *slog.Logger

	// Interval governs reconciliation, which probes every node and re-applies
	// drifted routes.
	Interval time.Duration

	// SampleInterval governs runtime sampling: whether nodes answer, and
	// liveness and latency per hop.
	// It is far shorter than Interval because sampling uses short SSH commands
	// over pooled connections, while reconciliation probes every node and
	// compares every config.
	SampleInterval time.Duration

	// TrafficInterval governs byte counter collection. It costs one command
	// per node regardless of how many routes cross it, so it is cheap enough
	// to run often, but the counters are cumulative — polling faster only
	// changes how promptly the panel notices, never the totals.
	TrafficInterval time.Duration

	// Notify receives machine and route alerts. Nil drops them.
	Notify Notifier
}

func New(cfg Config) *Watcher {
	interval := cfg.Interval
	if interval <= 0 {
		interval = 5 * time.Minute
	}
	sample := cfg.SampleInterval
	if sample <= 0 {
		sample = 10 * time.Second
	}
	traffic := cfg.TrafficInterval
	if traffic <= 0 {
		traffic = 20 * time.Second
	}
	return &Watcher{
		svc: cfg.Service, store: cfg.Store, log: cfg.Logger,
		interval: interval, sample: sample, traffic: traffic, notify: cfg.Notify,
	}
}

// Run blocks until ctx is cancelled.
//
// The maintenance loops are separate goroutines because they operate on wildly
// different timescales: a reconcile probes every node, UDP check included, and
// takes minutes on a fleet of any size. Sharing one loop let it starve the
// sampler for that entire stretch, which is the opposite of what a fast
// sample interval promises.
func (w *Watcher) Run(ctx context.Context) {
	var wg sync.WaitGroup
	wg.Add(10)

	go func() {
		defer wg.Done()
		w.loop(ctx, w.interval, w.reconcile, true)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, w.sample, w.sampleRoutes, true)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, w.sample, w.checkNodes, true)
	}()
	go func() {
		defer wg.Done()
		w.collectSingBoxLoop(ctx)
	}()
	go func() {
		defer wg.Done()
		w.trafficLoop(ctx)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, connAuditInterval, w.collectConnAudit, true)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, w.sample, w.checkAlerts, false)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, onlinePeersInterval, w.collectOnlinePeers, true)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, ipGeoRefreshInterval, w.refreshIPGeo, true)
	}()
	go func() {
		defer wg.Done()
		w.loop(ctx, w.interval, w.reinstallAgents, true)
	}()

	wg.Wait()
}

// checkAlerts reports machines and routes whose state changed since the
// last pass. A delivery that fails is logged and not retried: resending a
// message whose fate is unknown risks the same alert twice, and the next
// change is reported regardless.
func (w *Watcher) checkAlerts(ctx context.Context) {
	text, err := w.svc.AlertDigest(ctx)
	if err != nil {
		w.log.Error("evaluate alerts", "error", err)
		return
	}
	if text == "" || w.notify == nil {
		return
	}
	if err := w.notify(ctx, text); err != nil {
		w.log.Warn("alert not delivered", "error", err)
	}
}

func (w *Watcher) checkNodes(ctx context.Context) {
	nodes, err := w.store.ListNodes(ctx)
	if err != nil {
		w.log.Error("list nodes to check", "error", err)
		return
	}

	forEachConcurrently(ctx, nodes, sampleConcurrency, w.sample,
		func(ctx context.Context, node *model.Node) {
			if err := w.svc.CheckNode(ctx, node); err != nil {
				w.log.Debug("node check failed", "node", node.Name, "error", err)
			}
		})
}

// singBoxInterval is how often proxy nodes are read. What one carries between
// two reads is how far it can run past its quota.
const singBoxInterval = 5 * time.Second

// singBoxBudget bounds one read of a machine, with the nodes it has to stop or
// start.
const singBoxBudget = 30 * time.Second

// collectSingBoxLoop reads each machine on its own: one that hangs is left out
// of the rounds until it is done, and holds up no other.
func (w *Watcher) collectSingBoxLoop(ctx context.Context) {
	var running sync.WaitGroup
	defer running.Wait()
	w.loop(ctx, singBoxInterval, func(ctx context.Context) {
		nodes, err := w.store.ListNodes(ctx)
		if err != nil {
			w.log.Error("list nodes to read proxy nodes on", "error", err)
			return
		}
		for _, node := range nodes {
			if _, busy := w.collecting.LoadOrStore(node.ID, true); busy {
				continue
			}
			running.Add(1)
			go func() {
				defer running.Done()
				defer w.collecting.Delete(node.ID)
				ctx, cancel := context.WithTimeout(ctx, singBoxBudget)
				defer cancel()
				if err := w.svc.CollectSingBox(ctx, node); err != nil {
					w.log.Debug("proxy node collection incomplete", "node", node.Name, "error", err)
				}
			}()
		}
	}, true)
}

// connAuditInterval is how often node and landing logs are read for the
// traffic audit. Each read fetches all that was appended since the last one, so
// the interval decides only how soon a record shows up.
const connAuditInterval = 30 * time.Second

// onlinePeersInterval is how often route entries are asked who is
// connected. An answer is two kernel tables read by the agent, and a
// connection shorter than this may be missed, which the online window makes
// up for: a client stays listed for minutes after it was last seen.
const onlinePeersInterval = 30 * time.Second

func (w *Watcher) collectOnlinePeers(ctx context.Context) {
	if err := w.svc.CollectOnlinePeers(ctx); err != nil {
		w.log.Warn("collect online addresses", "error", err)
	}
}

// ipGeoRefreshInterval is how often the address databases are checked for
// an update. They change a few times a month.
const ipGeoRefreshInterval = 24 * time.Hour

func (w *Watcher) refreshIPGeo(ctx context.Context) {
	if err := w.svc.RefreshIPGeo(ctx); err != nil {
		w.log.Warn("refresh address location databases", "error", err)
	}
}

func (w *Watcher) reinstallAgents(ctx context.Context) {
	if err := w.svc.ReinstallAgents(ctx); err != nil {
		w.log.Error("reinstall agents", "error", err)
	}
}

func (w *Watcher) collectConnAudit(ctx context.Context) {
	for behind := true; behind && ctx.Err() == nil; {
		var err error
		if behind, err = w.svc.CollectConnAudit(ctx); err != nil {
			w.log.Debug("traffic audit collection failed", "error", err)
		}
	}
}

// loop runs fn on a ticker, optionally once up front.
func (w *Watcher) loop(ctx context.Context, every time.Duration, fn func(context.Context), immediate bool) {
	ticker := time.NewTicker(every)
	defer ticker.Stop()

	if immediate {
		fn(ctx)
	}
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			fn(ctx)
		}
	}
}

// sampleConcurrency bounds how many routes are sampled at once. The work is
// almost entirely waiting on the network, so a handful of routes in flight
// costs nothing locally; the cap exists to keep a node that carries many
// routes from being asked everything simultaneously.
const sampleConcurrency = 4

// sampleRoutes refreshes the liveness and timings shown on the route list.
//
// Each route gets its own budget, and routes are sampled concurrently. Sharing
// one budget across a serial pass meant a route that timed out spent it on
// behalf of everyone behind it: a single dead landing address costs eight
// seconds per probe, two of them exhausted one sampling round, and since
// routes are listed by name the same tail was starved every single round. The
// panel then showed those routes as unsampled — which is honest, but the cause
// was the panel's own scheduling rather than anything wrong with them.
//
// Rounds cannot overlap because the ticker calls this synchronously, so a slow
// round delays the next one instead of stacking on top of it.
func (w *Watcher) sampleRoutes(ctx context.Context) {
	routes, err := w.svc.Routes(ctx)
	if err != nil {
		w.log.Error("list routes for sampling", "error", err)
		return
	}

	enabled := routes[:0:0]
	for _, route := range routes {
		if route.Enabled {
			enabled = append(enabled, route)
		}
	}

	forEachConcurrently(ctx, enabled, sampleConcurrency, w.sample,
		func(ctx context.Context, route *model.Route) {
			if err := w.svc.SampleRoute(ctx, route.ID); err != nil {
				// An unreachable node is ordinary here and already visible as
				// the node's status, so this stays at debug rather than crying
				// wolf every half minute.
				w.log.Debug("route sample failed", "route", route.Name, "error", err)
			}
		})
}

// forEachConcurrently runs fn over items, at most limit at a time, handing
// each call its own budget so that one slow item cannot spend another's.
func forEachConcurrently[T any](
	ctx context.Context,
	items []*T,
	limit int,
	budget time.Duration,
	fn func(context.Context, *T),
) {
	var wg sync.WaitGroup
	slots := make(chan struct{}, limit)

	for _, item := range items {
		select {
		case <-ctx.Done():
			wg.Wait()
			return
		case slots <- struct{}{}:
		}

		wg.Add(1)
		go func(item *T) {
			defer wg.Done()
			defer func() { <-slots }()

			deadline, cancel := context.WithTimeout(ctx, budget)
			defer cancel()
			fn(deadline, item)
		}(item)
	}
	wg.Wait()
}

// nearQuotaInterval is how often counters are read while some route is close
// to its quota.
const nearQuotaInterval = 5 * time.Second

// trafficPhaseBudget bounds each phase of a collection round. It is not the
// polling interval: nodes are read one after another, and a machine that died
// since it was last marked online holds its phase for the whole SSH timeout.
// Tying the budget to a short interval would let that one machine leave every
// node behind it unread for the round.
const trafficPhaseBudget = time.Minute

// trafficLoop collects byte counters and enforces quotas, looking more often
// while some route is close to its limit.
//
// A quota can only be acted on at a poll, so whatever the route carries between
// two polls is overshoot. Even at twenty seconds apart a saturated gigabit link
// can run a couple of gigabytes past its allowance; tightening the interval as
// a route approaches its cap keeps that within reason without polling every
// node every few seconds for the rest of the time.
func (w *Watcher) trafficLoop(ctx context.Context) {
	for {
		wait := w.traffic
		if w.collectTraffic(ctx) {
			wait = min(w.traffic, nearQuotaInterval)
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
	}
}

// collectTraffic folds every node's byte counters into the stored totals and
// applies quotas. It reports whether any capped route is near its limit.
func (w *Watcher) collectTraffic(ctx context.Context) bool {
	// Each phase owns its deadline: a machine that hangs cannot keep quotas from
	// being enforced.
	realmCtx, realmCancel := context.WithTimeout(ctx, trafficPhaseBudget)
	if err := w.svc.CollectTraffic(realmCtx); err != nil {
		w.log.Debug("traffic collection incomplete", "error", err)
	}
	realmCancel()
	enforceCtx, enforceCancel := context.WithTimeout(ctx, trafficPhaseBudget)
	near, err := w.svc.EnforceQuotas(enforceCtx)
	enforceCancel()
	if err != nil {
		w.log.Error("quota enforcement incomplete", "error", err)
	}
	return near
}

func (w *Watcher) reconcile(ctx context.Context) {
	if err := w.store.PurgeExpiredEnrollTokens(ctx); err != nil {
		w.log.Error("purge expired enroll tokens", "error", err)
	}
	w.refreshNodeStatus(ctx)
	w.reconcileRoutes(ctx)
	if err := w.svc.RemoveOrphanRelays(ctx); err != nil {
		w.log.Warn("orphan relay scan incomplete", "error", err)
	}
}

// refreshNodeStatus records which nodes are currently reachable.
func (w *Watcher) refreshNodeStatus(ctx context.Context) {
	nodes, err := w.store.ListNodes(ctx)
	if err != nil {
		w.log.Error("list nodes", "error", err)
		return
	}

	for _, node := range nodes {
		select {
		case <-ctx.Done():
			return
		default:
		}

		probeCtx, cancel := context.WithTimeout(ctx, 45*time.Second)
		_, err := w.svc.ProbeNode(probeCtx, node.ID)
		cancel()

		if err != nil {
			w.log.Warn("node probe failed", "node", node.Name, "error", err)
			now := time.Now().UTC()
			if serr := w.store.SetNodeStatus(ctx, node.ID, model.StatusOffline, &now); serr != nil {
				w.log.Error("set node offline", "node", node.Name, "error", serr)
			}
		}
	}
}

// reconcileRoutes re-applies every enabled route.
//
// Apply is idempotent by hash: a config that already matches on a running
// service is left completely alone, so this costs a comparison per hop and
// touches nothing that has not drifted.
//
// It deliberately does not gate on liveness. Gating there caught a relay that
// had died but never a config someone had edited by hand — the process keeps
// running happily on the edited file, and the drift would survive until the
// next manual deploy. Rewriting it restarts the relay, which is the point:
// what the node is running is no longer what the panel was asked for.
func (w *Watcher) reconcileRoutes(ctx context.Context) {
	routes, err := w.svc.Routes(ctx)
	if err != nil {
		w.log.Error("list routes for reconcile", "error", err)
		return
	}

	for _, route := range routes {
		select {
		case <-ctx.Done():
			return
		default:
		}
		if !route.Enabled {
			continue
		}

		applyCtx, cancel := context.WithTimeout(ctx, 3*time.Minute)
		result, err := w.svc.ReconcileRoute(applyCtx, route.ID)
		cancel()

		if err != nil {
			w.log.Error("reconcile route", "route", route.Name, "error", err)
			continue
		}
		if result == nil {
			continue
		}
		if result.Failed() {
			for _, hop := range result.Hops {
				if hop.Error != "" {
					w.log.Error("reconcile hop failed",
						"route", route.Name, "node", hop.NodeName, "error", hop.Error)
				}
			}
			continue
		}

		// Only a hop that actually changed is worth a line in the log; a quiet
		// reconcile of a healthy fleet should stay quiet.
		for _, hop := range result.Hops {
			if hop.Changed {
				w.log.Warn("node state had drifted, corrected",
					"route", route.Name, "node", hop.NodeName, "action", hop.Action)
			}
		}
	}
}
