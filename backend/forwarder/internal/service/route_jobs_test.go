package service

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/model"
	"github.com/moli721/hop/backend/forwarder/internal/sshtest"
	"github.com/moli721/hop/backend/forwarder/internal/sshx"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/storetest"
)

// newMachineService is a service that can reach the machines seedMachine makes.
func newMachineService(t *testing.T) *Service {
	t.Helper()
	st, s := newTestLookup(t)
	s.pool = sshx.NewPool(sshx.NewDialer(st, plainSecret{}, st, 5*time.Second))
	t.Cleanup(s.pool.Close)
	return s
}

func seedMachine(t *testing.T, s *Service, name string, run sshtest.Command) *model.Node {
	t.Helper()
	n := &model.Node{
		Name: name, Host: "127.0.0.1", SSHPort: sshtest.Machine(t, run), SSHUser: "root",
		AuthType: model.AuthPassword, AuthSecret: []byte("x"), PortStart: 10000, PortEnd: 65535,
		Arch: "amd64", InitSystem: model.InitSystemd, Status: model.StatusOnline,
	}
	if err := storetest.CreateNode(t.Context(), s.store, n); err != nil {
		t.Fatal(err)
	}
	return n
}

// machineWork replaces what a routeJobs does on machines and writes it down.
type machineWork struct {
	s *Service

	mu      sync.Mutex
	log     []string
	failing error
	hold    map[string]chan struct{}
	entered chan string
}

func watchWork(s *Service) *machineWork {
	w := &machineWork{s: s, hold: map[string]chan struct{}{}, entered: make(chan string, 100)}
	s.jobs.apply = func(ctx context.Context, id int64) (*applier.Result, error) {
		if err := w.do(ctx, fmt.Sprintf("apply %d", id)); err != nil {
			return nil, err
		}
		route, err := s.store.RouteByID(ctx, id)
		if err != nil {
			return nil, err
		}
		result := &applier.Result{RouteName: route.Name}
		for _, hop := range route.Hops {
			if err := s.store.SetHopRunning(ctx, id, hop.HopOrder, true); err != nil {
				return nil, err
			}
			result.Hops = append(result.Hops, applier.HopOutcome{HopOrder: hop.HopOrder, Action: "restarted"})
		}
		return result, nil
	}
	s.jobs.remove = func(ctx context.Context, id int64) ([]RouteLeftover, error) {
		if err := w.do(ctx, fmt.Sprintf("remove %d", id)); err != nil {
			return nil, err
		}
		return nil, s.store.DeleteRoute(ctx, id)
	}
	return w
}

func (w *machineWork) do(ctx context.Context, what string) error {
	w.mu.Lock()
	w.log = append(w.log, what)
	hold, failing := w.hold[what], w.failing
	w.mu.Unlock()
	w.entered <- what
	if hold != nil {
		select {
		case <-hold:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	return failing
}

// block makes the work wait until the returned function is called.
func (w *machineWork) block(what string) (release func()) {
	w.mu.Lock()
	defer w.mu.Unlock()
	hold := make(chan struct{})
	w.hold[what] = hold
	return sync.OnceFunc(func() { close(hold) })
}

func (w *machineWork) await(t *testing.T, what string) {
	t.Helper()
	select {
	case got := <-w.entered:
		if got != what {
			t.Fatalf("started %q, want %q", got, what)
		}
	case <-time.After(3 * time.Second):
		t.Fatalf("%q did not start", what)
	}
}

func (w *machineWork) count(what string) (n int) {
	w.mu.Lock()
	defer w.mu.Unlock()
	for _, done := range w.log {
		if strings.HasPrefix(done, what) {
			n++
		}
	}
	return n
}

func eventually(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); !ok(); time.Sleep(5 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("still waiting for: " + what)
		}
	}
}

func (s *Service) idle() bool {
	work := s.RouteWork(0)
	return len(work.SyncingIDs)+len(work.DeletingIDs) == 0
}

func eventKinds(work RouteWork) (kinds []string) {
	for _, e := range work.Events {
		kinds = append(kinds, fmt.Sprintf("%s %d %v", e.Kind, e.RouteID, e.OK))
	}
	return kinds
}

func routeInput(name string, port int, nodes ...int64) RouteInput {
	return RouteInput{Name: name, Target: "198.51.100.9:443", Protocol: model.ProtocolTCP, EntryPort: &port, Enabled: true, NodeIDs: nodes}
}

func TestDeletedRouteDisappearsAtOnce(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	s.online = newOnlineIPs()
	w := watchWork(s)
	hk, jp := seedMachine(t, s, "HK", sshtest.Succeed), seedMachine(t, s, "JP", sshtest.Succeed)
	gone := seedRoute(t, s.store, "going", 21000, true, hk.ID)
	kept := seedRoute(t, s.store, "staying", 22000, true, jp.ID)
	quota := int64(1000)
	for _, r := range []*model.Route{gone, kept} {
		r.QuotaBytes = &quota
		if err := s.store.UpdateRoute(ctx, r); err != nil {
			t.Fatal(err)
		}
		for _, raw := range []uint64{1, 100} {
			if err := s.store.RecordTraffic(ctx, r.ID, 0, raw, raw, time.Now().Format("2006-01-02"), true); err != nil {
				t.Fatal(err)
			}
		}
	}
	release := w.block(fmt.Sprintf("remove %d", gone.ID))
	defer release()

	start := time.Now()
	if err := s.DeleteRoute(ctx, gone.ID, nil); err != nil {
		t.Fatal(err)
	}
	if took := time.Since(start); took > 80*time.Millisecond {
		t.Fatalf("the delete kept the page waiting for %s", took)
	}
	w.await(t, fmt.Sprintf("remove %d", gone.ID))
	if err := s.DeleteRoute(ctx, gone.ID, nil); err != nil {
		t.Fatalf("deleting twice: %v", err)
	}

	only := []int64{kept.ID}
	seen := map[string][]int64{}
	routes, err := s.Routes(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range routes {
		seen["routes"] = append(seen["routes"], r.ID)
	}
	statuses, err := s.RouteStatuses(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range statuses {
		seen["status"] = append(seen["status"], r.RouteID)
	}
	quotas, err := s.QuotaStates(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for _, q := range quotas {
		seen["quotas"] = append(seen["quotas"], q.RouteID)
	}
	traffic, err := s.RouteTraffic(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for id := range traffic {
		seen["traffic"] = append(seen["traffic"], id)
	}
	for _, page := range []string{"routes", "status", "quotas", "traffic"} {
		if !slices.Equal(seen[page], only) {
			t.Errorf("%s shows %v, want %v", page, seen[page], only)
		}
	}
	for what, err := range map[string]error{
		"read": second(s.Route(ctx, gone.ID)), "apply": second(s.ApplyRoute(ctx, gone.ID)), "start": second(s.StartRoute(ctx, gone.ID)),
		"stop": s.StopRoute(ctx, gone.ID), "verify": second(s.VerifyRoute(ctx, gone.ID)),
	} {
		if !errors.Is(err, ErrRouteDeleted) {
			t.Errorf("%s: %v", what, err)
		}
	}
	// The page only knows the routes it shows.
	if err := s.ReorderRoutes(ctx, only); err != nil {
		t.Fatalf("reorder: %v", err)
	}

	release()
	eventually(t, "the route to be gone", s.idle)
	if got, want := eventKinds(s.RouteWork(0)), []string{fmt.Sprintf("delete_done %d true", gone.ID)}; !slices.Equal(got, want) {
		t.Fatalf("events %v, want %v", got, want)
	}
	if work := s.RouteWork(s.RouteWork(0).Seq); len(work.Events) != 0 {
		t.Fatalf("old events came again: %+v", work.Events)
	}
}

// second is the error of a call whose result does not matter.
func second[T any](_ T, err error) error { return err }

// What replaces a deleted route waits until the port, or the name, is free.
func TestNewRouteWaitsForTheOneItReplaces(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	hk, jp, sg := seedMachine(t, s, "HK", sshtest.Succeed), seedMachine(t, s, "JP", sshtest.Succeed), seedMachine(t, s, "SG", sshtest.Succeed)
	old := seedRoute(t, s.store, "same name", 25000, true, hk.ID)
	release := w.block(fmt.Sprintf("remove %d", old.ID))
	defer release()
	if err := s.DeleteRoute(ctx, old.ID, nil); err != nil {
		t.Fatal(err)
	}
	w.await(t, fmt.Sprintf("remove %d", old.ID))

	created := make(chan error, 2)
	for _, in := range []RouteInput{routeInput("same port", 25000, hk.ID), routeInput("same name", 26000, jp.ID)} {
		go func() {
			_, _, err := s.CreateRoute(ctx, in)
			created <- err
		}()
	}
	select {
	case err := <-created:
		t.Fatalf("created before the old route was gone: %v", err)
	case <-time.After(100 * time.Millisecond):
	}
	// Anything else on a free machine goes ahead.
	if _, _, err := s.CreateRoute(ctx, routeInput("unrelated", 27000, sg.ID)); err != nil {
		t.Fatal(err)
	}
	release()
	for range 2 {
		if err := <-created; err != nil {
			t.Fatal(err)
		}
	}
	eventually(t, "the deployments", s.idle)
	if n := w.count("apply"); n != 3 {
		t.Fatalf("%d deployments, want 3", n)
	}
}

func TestMachineWaitsForItsRoutesToBeCleanedUp(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	node := seedMachine(t, s, "HK", sshtest.Succeed)
	route := seedRoute(t, s.store, "going", 21500, true, node.ID)
	if err := s.DeleteNode(ctx, node.ID, true); !errors.Is(err, ErrNodeInUse) {
		t.Fatalf("a machine with a route was deleted: %v", err)
	}
	release := w.block(fmt.Sprintf("remove %d", route.ID))
	if err := s.DeleteRoute(ctx, route.ID, nil); err != nil {
		t.Fatal(err)
	}
	time.AfterFunc(50*time.Millisecond, release)
	if err := s.DeleteNode(ctx, node.ID, false); err != nil {
		t.Fatal(err)
	}
	if _, err := s.store.NodeByID(ctx, node.ID); !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("machine still there: %v", err)
	}
}

// Work on one machine keeps to the order it was asked for. A later request may
// overtake only where it needs none of the machines somebody waits for.
func TestMachinesServeInOrder(t *testing.T) {
	_, s := newTestLookup(t)
	j := s.jobs
	hold, err := j.reserve(t.Context(), routeName{}, 1)
	if err != nil {
		t.Fatal(err)
	}
	j.mu.Lock()
	both, after, free := j.join(routeName{}, []int64{1, 2}), j.join(routeName{}, []int64{2}), j.join(routeName{}, []int64{3, 3})
	j.mu.Unlock()
	ready := func() (got []bool) {
		for _, t := range []*turn{both, after, free} {
			select {
			case <-t.ready:
				got = append(got, true)
			default:
				got = append(got, false)
			}
		}
		return got
	}
	if got := ready(); !slices.Equal(got, []bool{false, false, true}) {
		t.Fatalf("while machine 1 is in use: %v", got)
	}
	hold()
	hold() // releasing twice must not free somebody else's machine
	if got := ready(); !slices.Equal(got, []bool{true, false, true}) {
		t.Fatalf("after machine 1 is free: %v", got)
	}
	j.release(both)
	if got := ready(); !slices.Equal(got, []bool{true, true, true}) {
		t.Fatalf("after machine 2 is free: %v", got)
	}

	// Whoever gives up leaves the queue, and those behind move up.
	ctx, cancel := context.WithCancel(t.Context())
	waiting := make(chan error)
	go func() { waiting <- second(j.reserve(ctx, routeName{}, 2, 4)) }()
	eventually(t, "the request to queue", func() bool { j.mu.Lock(); defer j.mu.Unlock(); return len(j.queue) == 1 })
	j.mu.Lock()
	behind := j.join(routeName{}, []int64{4})
	j.mu.Unlock()
	cancel()
	if err := <-waiting; !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	select {
	case <-behind.ready:
	case <-time.After(time.Second):
		t.Fatal("the queue is stuck behind a request that gave up")
	}
	j.mu.Lock()
	tooLong := j.join(routeName{}, []int64{4})
	j.mu.Unlock()
	if err := j.wait(t.Context(), tooLong, time.Millisecond); !errors.Is(err, ErrMachineBusy) {
		t.Fatalf("waited past the limit: %v", err)
	}
}

func TestSavingDeploysOnlyWhatChanged(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	node := seedMachine(t, s, "HK", sshtest.Succeed)
	release := w.block("apply 1")
	in := routeInput("first", 23000, node.ID)
	route, queued, err := s.CreateRoute(ctx, in)
	if err != nil || !queued || route.ID != 1 {
		t.Fatalf("created %+v, queued %v, %v", route, queued, err)
	}
	w.await(t, "apply 1")

	// Not running yet, but about to be.
	if err := s.store.SetHopRunning(ctx, 1, 0, false); err != nil {
		t.Fatal(err)
	}
	running := func() *bool {
		t.Helper()
		statuses, err := s.RouteStatuses(ctx)
		if err != nil || len(statuses) != 1 {
			t.Fatal(statuses, err)
		}
		return statuses[0].Hops[0].Running
	}
	if got := running(); got != nil {
		t.Fatalf("shown as running=%v while being deployed", *got)
	}
	if got := s.RouteWork(0).SyncingIDs; !slices.Equal(got, []int64{1}) {
		t.Fatalf("syncing %v", got)
	}
	release()
	eventually(t, "the deployment", s.idle)
	if got := running(); got == nil || !*got {
		t.Fatal("not shown as running afterwards")
	}

	save := func(what string, change func(*RouteInput), want bool) {
		t.Helper()
		change(&in)
		before := w.count("apply")
		if _, queued, err = s.UpdateRoute(ctx, 1, in); err != nil || queued != want {
			t.Fatalf("%s: queued %v, %v", what, queued, err)
		}
		eventually(t, what, s.idle)
		if got := w.count("apply") - before; got != map[bool]int{true: 1}[want] {
			t.Fatalf("%s: %d deployments", what, got)
		}
	}
	quota := int64(50 << 30)
	save("rename", func(in *RouteInput) { in.Name, in.QuotaBytes = "renamed", &quota }, false)
	save("new target", func(in *RouteInput) { in.Target = "198.51.100.99:8443" }, true)
	if err := s.store.SetHopRunning(ctx, 1, 0, false); err != nil {
		t.Fatal(err)
	}
	save("rename of a broken route", func(in *RouteInput) { in.Name = "renamed again" }, true)
	save("a stopped route", func(in *RouteInput) { in.Enabled, in.Target = false, "198.51.100.1:1" }, false)
	if _, err := s.ApplyRoute(ctx, 1); !errors.Is(err, ErrRouteStopped) {
		t.Fatalf("a stopped route was deployed: %v", err)
	}
}

// However often a route is saved while its machine is busy, it is deployed
// once, the way it was saved last.
func TestSavesInARowDeployOnce(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	node := seedMachine(t, s, "SG", sshtest.Succeed)
	route := seedRoute(t, s.store, "busy", 24000, true, node.ID)
	release, err := s.jobs.reserve(ctx, routeName{}, node.ID)
	if err != nil {
		t.Fatal(err)
	}
	for i := range 5 {
		route.Name = fmt.Sprintf("edit %d", i)
		if !s.jobs.saved(nil, route) {
			t.Fatal("not queued")
		}
	}
	if w.count("apply") != 0 {
		t.Fatal("deployed on a machine in use")
	}
	release()
	eventually(t, "the deployment", s.idle)
	if n := w.count("apply"); n != 1 {
		t.Fatalf("%d deployments, want 1", n)
	}
	events := s.RouteWork(0).Events
	if len(events) != 1 || events[0].RouteName != "edit 4" || !strings.Contains(events[0].Message, "已自动下发并生效") {
		t.Fatalf("events %+v", events)
	}
}

// Deploying by hand what is just being deployed gives that result.
func TestDeployingByHandJoinsTheBackground(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	node := seedMachine(t, s, "HK", sshtest.Succeed)
	release := w.block("apply 1")
	in := routeInput("both", 29100, node.ID)
	if _, _, err := s.CreateRoute(ctx, in); err != nil {
		t.Fatal(err)
	}
	w.await(t, "apply 1")
	byHand := make(chan error, 1)
	go func() {
		result, err := s.ApplyRoute(ctx, 1)
		if err == nil && (result.RouteName != "both" || len(result.Hops) != 1) {
			err = fmt.Errorf("result %+v", result)
		}
		byHand <- err
	}()
	time.Sleep(50 * time.Millisecond)
	release()
	if err := <-byHand; err != nil {
		t.Fatal(err)
	}
	eventually(t, "the deployment", s.idle)
	if n := w.count("apply"); n != 1 {
		t.Fatalf("%d deployments, want 1", n)
	}
}

func TestFailedDeploymentIsRememberedUntilOneSucceeds(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	node := seedMachine(t, s, "HK", sshtest.Succeed)
	w.failing = errors.New("机器没有回应")
	if _, _, err := s.CreateRoute(ctx, routeInput("broken", 29200, node.ID)); err != nil {
		t.Fatal(err)
	}
	eventually(t, "the deployment", s.idle)
	work := s.RouteWork(0)
	if work.RouteErrors[1] != "机器没有回应" || !slices.Equal(eventKinds(work), []string{"apply_error 1 false"}) {
		t.Fatalf("work %+v", work)
	}
	w.mu.Lock()
	w.failing = nil
	w.mu.Unlock()
	if _, err := s.ApplyRoute(ctx, 1); err != nil {
		t.Fatal(err)
	}
	if work = s.RouteWork(0); len(work.RouteErrors) != 0 {
		t.Fatalf("errors %v", work.RouteErrors)
	}
}

func TestDeploymentErrorsNameTheMachine(t *testing.T) {
	result := &applier.Result{Hops: []applier.HopOutcome{
		{NodeName: "HK", Error: applier.UpstreamFailed}, {NodeName: "JP", Error: "端口被占用"}, {HopOrder: 2, Error: "连不上"},
	}}
	if got, want := applyErrors(result, nil), "JP：端口被占用；第 3 跳：连不上"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
	if got := applyErrors(&applier.Result{}, nil); got == "" {
		t.Fatal("no reason given")
	}
}

func TestDeleteTriesThreeTimesAndTellsWhatStayed(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	node := seedMachine(t, s, "HK-Edge", sshtest.Succeed)
	for i, c := range []struct {
		name  string
		tries int
		ok    bool
		want  string
		fail  func(try int) ([]RouteLeftover, error)
	}{
		{"works the third time", 3, true, "", func(try int) ([]RouteLeftover, error) {
			if try < 3 {
				return nil, errors.New("database is locked")
			}
			return nil, nil
		}},
		{"never works", 3, false, "后台删除异常：database is locked", func(int) ([]RouteLeftover, error) {
			return nil, errors.New("database is locked")
		}},
		{"already gone", 1, true, "", func(int) ([]RouteLeftover, error) { return nil, store.ErrNotFound }},
		{"left something", 1, true, "已删除，但以下节点未当场清理远端转发：HK-Edge（dial tcp timeout）", func(int) ([]RouteLeftover, error) {
			return []RouteLeftover{{NodeID: node.ID, NodeName: node.Name, Reason: "dial tcp timeout"}}, nil
		}},
	} {
		route := seedRoute(t, s.store, c.name, 27000+i, true, node.ID)
		tries := 0
		s.jobs.remove = func(ctx context.Context, id int64) ([]RouteLeftover, error) {
			tries++
			return c.fail(tries)
		}
		var notice string
		since := s.RouteWork(0).Seq
		if err := s.DeleteRoute(ctx, route.ID, func(text string) { notice = text }); err != nil {
			t.Fatal(err)
		}
		eventually(t, c.name, s.idle)
		events := s.RouteWork(since).Events
		if len(events) != 1 || events[0].OK != c.ok || tries != c.tries {
			t.Fatalf("%s: %d tries, events %+v", c.name, tries, events)
		}
		kind := "delete_done"
		if c.want != "" {
			kind = "delete_leftovers"
		}
		if events[0].Kind != kind || !strings.Contains(notice, c.want) || (notice != "") != (c.want != "") {
			t.Fatalf("%s: event %+v, notice %q", c.name, events[0], notice)
		}
	}
}

// Stopping Hop drops what still waits and cancels what does not end in time.
// A route not yet deleted is still there after the restart.
func TestClosingEndsTheBackgroundWork(t *testing.T) {
	ctx := t.Context()
	s := newMachineService(t)
	w := watchWork(s)
	node := seedMachine(t, s, "HK", sshtest.Succeed)
	going, waiting := seedRoute(t, s.store, "going", 21000, true, node.ID), seedRoute(t, s.store, "waiting", 22000, true, node.ID)
	defer w.block(fmt.Sprintf("remove %d", going.ID))()
	if err := s.DeleteRoute(ctx, going.ID, nil); err != nil {
		t.Fatal(err)
	}
	w.await(t, fmt.Sprintf("remove %d", going.ID))
	if !s.jobs.saved(nil, waiting) {
		t.Fatal("not queued")
	}
	start := time.Now()
	s.CloseRouteJobs(100 * time.Millisecond)
	if took := time.Since(start); took > 2*time.Second {
		t.Fatalf("took %s to stop", took)
	}
	if n := w.count("apply"); n != 0 {
		t.Fatalf("%d deployments started while stopping", n)
	}
	if err := s.DeleteRoute(ctx, waiting.ID, nil); !errors.Is(err, ErrStopping) {
		t.Fatalf("accepted new work: %v", err)
	}
	for _, r := range []*model.Route{going, waiting} {
		if _, err := s.store.RouteByID(ctx, r.ID); err != nil {
			t.Fatalf("route %q lost: %v", r.Name, err)
		}
	}
}
