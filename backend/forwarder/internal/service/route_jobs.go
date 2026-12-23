package service

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/store"
)

const (
	// machineWait is how long a request waits for earlier work on its machines.
	machineWait = 45 * time.Second
	// runningWell is how recently every hop must have been seen running for a
	// save that changes nothing on the machines to skip the deployment.
	runningWell = 50 * time.Second

	removalAttempts = 3
	keptRouteEvents = 256
)

var (
	ErrMachineBusy  = errors.New("同节点前序转发任务仍在执行中，请稍后重试")
	ErrStopping     = errors.New("服务正在关闭")
	ErrRouteDeleted = errors.New("链路已删除")
	ErrRouteStopped = errors.New("链路已停用，请点「启动」")
)

// routeJobs orders the work done on machines and does what need not keep a
// page waiting: a saved route is deployed and a deleted one cleaned up in the
// background. Work on one machine runs one at a time, first come first served.
type routeJobs struct {
	svc    *Service
	apply  func(context.Context, int64) (*applier.Result, error)
	remove func(context.Context, int64) ([]RouteLeftover, error)

	// quit ends the waiting when Hop stops, ctx what is still running then.
	quit   chan struct{}
	ctx    context.Context
	cancel context.CancelFunc
	active sync.WaitGroup

	mu       sync.Mutex
	busy     map[int64]bool
	queue    []*turn
	deleting map[int64]*model.Route
	pending  map[int64]*deployment
	running  map[int64]*deployment
	errs     map[int64]string
	seq      int64
	events   []RouteEvent
}

func newRouteJobs(s *Service) *routeJobs {
	ctx, cancel := context.WithCancel(context.Background())
	return &routeJobs{
		svc: s, apply: s.applyRoute, remove: s.deleteRoute,
		quit: make(chan struct{}), ctx: ctx, cancel: cancel,
		busy: map[int64]bool{}, deleting: map[int64]*model.Route{}, pending: map[int64]*deployment{},
		running: map[int64]*deployment{}, errs: map[int64]string{},
	}
}

// RouteEvent is something the background work finished.
type RouteEvent struct {
	Seq       int64  `json:"seq"`
	Kind      string `json:"kind"`
	RouteID   int64  `json:"route_id"`
	RouteName string `json:"route_name"`
	OK        bool   `json:"ok"`
	Message   string `json:"message"`
}

// RouteWork is what the route page follows after a save or a delete.
type RouteWork struct {
	Seq         int64            `json:"seq"`
	SyncingIDs  []int64          `json:"syncing_ids"`
	DeletingIDs []int64          `json:"deleting_ids"`
	RouteErrors map[int64]string `json:"route_errors"`
	Events      []RouteEvent     `json:"events"`
}

// routeName is what must be unique among routes. Without a name it stands for
// nothing.
type routeName struct {
	ipv6 bool
	name string
}

func nameOf(listenIPv6 bool, name string) routeName {
	return routeName{listenIPv6, strings.TrimSpace(name)}
}

// turn is a place in the queue for a set of machines.
type turn struct {
	nodes []int64
	// name, when set, also waits until a route called that is gone.
	name    routeName
	ready   chan struct{}
	holding bool
}

// join adds a turn at the end of the queue. Callers hold mu.
func (j *routeJobs) join(name routeName, nodes []int64) *turn {
	t := &turn{nodes: nodes, name: name, ready: make(chan struct{})}
	j.queue = append(j.queue, t)
	j.advance()
	return t
}

// advance starts every turn whose machines are neither in use nor promised to
// somebody further ahead. Callers hold mu.
func (j *routeJobs) advance() {
	taken := maps.Clone(j.busy)
	j.queue = slices.DeleteFunc(j.queue, func(t *turn) bool {
		free := !j.nameLeaving(t.name) && !slices.ContainsFunc(t.nodes, func(id int64) bool { return taken[id] })
		for _, id := range t.nodes {
			taken[id] = true
			if free {
				j.busy[id] = true
			}
		}
		if free {
			t.holding = true
			close(t.ready)
		}
		return free
	})
}

func (j *routeJobs) nameLeaving(name routeName) bool {
	if name.name == "" {
		return false
	}
	for _, r := range j.deleting {
		if nameOf(r.ListenIPv6, r.Name) == name {
			return true
		}
	}
	return false
}

// leave gives a turn up, whether it is waiting, holding machines or long over.
// Callers hold mu.
func (j *routeJobs) leave(t *turn) {
	if t.holding {
		t.holding = false
		for _, id := range t.nodes {
			delete(j.busy, id)
		}
	}
	j.queue = slices.DeleteFunc(j.queue, func(other *turn) bool { return other == t })
	j.advance()
}

func (j *routeJobs) release(t *turn) {
	j.mu.Lock()
	defer j.mu.Unlock()
	j.leave(t)
}

// wait blocks until it is the turn's turn. After an error the turn is over.
func (j *routeJobs) wait(ctx context.Context, t *turn, limit time.Duration) (err error) {
	timer := time.NewTimer(limit)
	defer timer.Stop()
	select {
	case <-t.ready:
		return nil
	case <-timer.C:
		err = ErrMachineBusy
	case <-ctx.Done():
		err = ctx.Err()
	case <-j.quit:
		err = ErrStopping
	}
	j.release(t)
	return err
}

// reserve waits for the machines and keeps them until release is called.
func (j *routeJobs) reserve(ctx context.Context, name routeName, nodes ...int64) (release func(), err error) {
	j.mu.Lock()
	t := j.join(name, nodes)
	j.mu.Unlock()
	if err := j.wait(ctx, t, machineWait); err != nil {
		return nil, err
	}
	return func() { j.release(t) }, nil
}

// start runs work that outlives the request. Callers hold mu.
func (j *routeJobs) start(work func()) {
	j.active.Add(1)
	go func() {
		defer j.active.Done()
		work()
	}()
}

func (j *routeJobs) stopped() bool {
	select {
	case <-j.quit:
		return true
	default:
		return false
	}
}

// stop refuses new work, gives what is running a moment to finish, then
// cancels it.
func (j *routeJobs) stop(grace time.Duration) {
	j.mu.Lock()
	close(j.quit)
	j.mu.Unlock()
	timer := time.AfterFunc(grace, j.cancel)
	defer timer.Stop()
	j.active.Wait()
	j.cancel()
}

// emit records an event. Callers hold mu.
func (j *routeJobs) emit(kind string, route int64, name string, ok bool, message string) {
	j.seq++
	j.events = append(j.events, RouteEvent{j.seq, kind, route, name, ok, message})
	j.events = j.events[max(0, len(j.events)-keptRouteEvents):]
}

func (j *routeJobs) state(since int64) RouteWork {
	j.mu.Lock()
	defer j.mu.Unlock()
	work := RouteWork{
		Seq: j.seq, SyncingIDs: []int64{}, DeletingIDs: slices.AppendSeq([]int64{}, maps.Keys(j.deleting)),
		RouteErrors: maps.Clone(j.errs), Events: []RouteEvent{},
	}
	for id := range j.pending {
		work.SyncingIDs = append(work.SyncingIDs, id)
	}
	for id := range j.running {
		if j.pending[id] == nil && j.deleting[id] == nil {
			work.SyncingIDs = append(work.SyncingIDs, id)
		}
	}
	for _, e := range j.events {
		if e.Seq > since {
			work.Events = append(work.Events, e)
		}
	}
	slices.Sort(work.SyncingIDs)
	slices.Sort(work.DeletingIDs)
	return work
}

func (j *routeJobs) isDeleting(id int64) bool {
	if j == nil {
		return false
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	return j.deleting[id] != nil
}

func (j *routeJobs) isSyncing(id int64) bool {
	if j == nil {
		return false
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	return j.pending[id] != nil || j.running[id] != nil
}

// deployment is one background deployment of a route. Saves that arrive
// before it starts join it.
type deployment struct {
	route int64
	name  string
	turn  *turn
	stop  context.CancelFunc
	// outdated is set when the route was saved again after this one started.
	outdated bool

	done   chan struct{}
	result *applier.Result
	err    error
}

// saved deploys a route that was just stored, unless its machines already run
// it like this. old is what it was before, nil for a new route. It reports
// whether a deployment was queued.
func (j *routeJobs) saved(old, route *model.Route) bool {
	j.mu.Lock()
	defer j.mu.Unlock()
	if !route.Enabled {
		j.dropPending(route.ID)
		delete(j.errs, route.ID)
		return false
	}
	if old != nil && j.errs[route.ID] == "" && sameDeployment(old, route) && runsWell(old, time.Now()) {
		return false
	}
	if j.stopped() || j.deleting[route.ID] != nil {
		return false
	}
	if current := j.running[route.ID]; current != nil {
		current.outdated = true
	}
	nodes := hopNodes(route)
	if waiting := j.pending[route.ID]; waiting != nil {
		if slices.Equal(waiting.turn.nodes, nodes) {
			waiting.name = route.Name
			return true
		}
		j.dropPending(route.ID)
	}
	ctx, stop := context.WithCancel(j.ctx)
	d := &deployment{route: route.ID, name: route.Name, turn: j.join(routeName{}, nodes), stop: stop, done: make(chan struct{})}
	j.pending[route.ID] = d
	j.start(func() { j.deploy(ctx, d) })
	return true
}

// dropPending forgets a deployment that has not started. Callers hold mu.
func (j *routeJobs) dropPending(id int64) {
	if d := j.pending[id]; d != nil {
		delete(j.pending, id)
		d.stop()
		j.leave(d.turn)
	}
}

func (j *routeJobs) deploy(ctx context.Context, d *deployment) {
	defer d.stop()
	budget := min(180*time.Second, max(45*time.Second, time.Duration(len(d.turn.nodes))*25*time.Second))
	err := j.wait(ctx, d.turn, max(time.Minute, budget+machineWait))

	j.mu.Lock()
	if j.pending[d.route] != d {
		j.leave(d.turn)
		j.mu.Unlock()
		return
	}
	delete(j.pending, d.route)
	j.running[d.route] = d
	j.mu.Unlock()

	var result *applier.Result
	if err == nil {
		applyCtx, cancel := context.WithTimeout(ctx, budget)
		result, err = j.svc.applyEnabled(applyCtx, d.route)
		cancel()
	}

	j.mu.Lock()
	defer j.mu.Unlock()
	delete(j.running, d.route)
	d.result, d.err = result, err
	close(d.done)
	if j.pending[d.route] == nil && j.deleting[d.route] == nil && !j.stopped() {
		switch {
		case errors.Is(err, store.ErrNotFound), errors.Is(err, ErrRouteStopped):
			delete(j.errs, d.route)
		case err == nil && !result.Failed():
			delete(j.errs, d.route)
			j.emit("apply_done", d.route, d.name, true, fmt.Sprintf("链路「%s」已自动下发并生效", d.name))
		default:
			reason := applyErrors(result, err)
			j.errs[d.route] = reason
			j.emit("apply_error", d.route, d.name, false, fmt.Sprintf("链路「%s」自动下发未完全成功：%s", d.name, reason))
		}
	}
	j.leave(d.turn)
}

// follow returns the deployment that is already doing what a deployment by
// hand asks for, or makes room for the latter.
func (j *routeJobs) follow(id int64) *deployment {
	j.mu.Lock()
	defer j.mu.Unlock()
	if d := j.running[id]; d != nil && !d.outdated && j.pending[id] == nil {
		return d
	}
	j.dropPending(id)
	return nil
}

func (j *routeJobs) cancelPending(id int64, clearError bool) {
	j.mu.Lock()
	defer j.mu.Unlock()
	j.dropPending(id)
	if clearError {
		delete(j.errs, id)
	}
}

// note keeps the error shown for a route in step with what was done by hand.
func (j *routeJobs) note(id int64, result *applier.Result, ok bool) {
	j.mu.Lock()
	defer j.mu.Unlock()
	switch {
	case result == nil || j.deleting[id] != nil:
	case ok:
		delete(j.errs, id)
	default:
		j.errs[id] = applyErrors(result, nil)
	}
}

// discard hides a route at once and cleans its machines up in the background.
// notice is told what stayed behind.
func (j *routeJobs) discard(route *model.Route, notice func(string)) error {
	j.mu.Lock()
	defer j.mu.Unlock()
	if j.stopped() {
		return ErrStopping
	}
	if j.deleting[route.ID] != nil {
		return nil
	}
	j.deleting[route.ID] = route
	delete(j.errs, route.ID)
	j.dropPending(route.ID)
	t := j.join(routeName{}, hopNodes(route))
	j.start(func() { j.cleanUp(route, t, notice) })
	return nil
}

func (j *routeJobs) cleanUp(route *model.Route, t *turn, notice func(string)) {
	budget := max(35*time.Second, time.Duration(len(t.nodes))*15*time.Second)
	err := j.wait(j.ctx, t, max(time.Minute, budget+machineWait))
	var leftovers []RouteLeftover
	for attempt := 1; err == nil; attempt++ {
		ctx, cancel := context.WithTimeout(j.ctx, budget)
		var failure error
		leftovers, failure = j.remove(ctx, route.ID)
		cancel()
		if failure == nil || errors.Is(failure, store.ErrNotFound) {
			break
		}
		if attempt == removalAttempts || j.stopped() {
			err = failure
			break
		}
		time.Sleep(time.Duration(attempt) * 400 * time.Millisecond)
	}
	if err != nil && j.stopped() {
		return // the route is still stored and shows up again after the restart
	}

	message := ""
	switch {
	case err != nil:
		message = fmt.Sprintf("链路「%s」后台删除异常：%s", route.Name, err)
	case len(leftovers) > 0:
		names := make([]string, len(leftovers))
		for i, l := range leftovers {
			names[i] = fmt.Sprintf("%s（%s）", l.NodeName, l.Reason)
		}
		message = fmt.Sprintf("链路「%s」已删除，但以下节点未当场清理远端转发：%s", route.Name, strings.Join(names, "；"))
	}
	if message != "" {
		j.svc.log.Warn("route not cleaned up completely", "route", route.Name, "detail", message)
		if notice != nil {
			notice(message)
		}
	}

	j.mu.Lock()
	defer j.mu.Unlock()
	delete(j.deleting, route.ID)
	if message != "" {
		j.emit("delete_leftovers", route.ID, route.Name, err == nil, message)
	} else {
		j.emit("delete_done", route.ID, route.Name, true, fmt.Sprintf("链路「%s」远端转发规则已清理完毕", route.Name))
	}
	j.leave(t)
}

func hopNodes(route *model.Route) []int64 {
	nodes := make([]int64, len(route.Hops))
	for i, hop := range route.Hops {
		nodes[i] = hop.NodeID
	}
	return nodes
}

// sameDeployment compares the parts of a route its machines have to know.
func sameDeployment(a, b *model.Route) bool {
	return a.Target == b.Target && a.Protocol == b.Protocol && a.ListenIPv6 == b.ListenIPv6 &&
		slices.EqualFunc(a.Hops, b.Hops, func(x, y model.RouteHop) bool {
			return x.NodeID == y.NodeID && x.RelayPort == y.RelayPort
		})
}

func runsWell(route *model.Route, now time.Time) bool {
	for _, hop := range route.Hops {
		if hop.Running == nil || !*hop.Running || hop.CheckedAt == nil || now.Sub(*hop.CheckedAt) > runningWell {
			return false
		}
	}
	return len(route.Hops) > 0
}

// applyErrors sums up why a deployment did not succeed. A hop skipped because
// the one behind it failed is not a reason of its own.
func applyErrors(result *applier.Result, err error) string {
	var parts []string
	if result != nil {
		for _, hop := range result.Hops {
			if hop.Error != "" && hop.Error != applier.UpstreamFailed {
				parts = append(parts, cmp.Or(hop.NodeName, fmt.Sprintf("第 %d 跳", hop.HopOrder+1))+"："+hop.Error)
			}
		}
	}
	if len(parts) == 0 && err != nil {
		parts = append(parts, err.Error())
	}
	return cmp.Or(strings.Join(parts, "；"), "远端节点下发未成功")
}
