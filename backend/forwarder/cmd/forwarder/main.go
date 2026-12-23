// Command hop-forwarder is the part of Hop that manages multi-hop relay chains
// and proxy nodes on machines reached over SSH. Hop's web server starts it,
// passes requests on to its socket and ends it.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/moli721/hop/backend/forwarder/internal/api"
	"github.com/moli721/hop/backend/forwarder/internal/applier"
	"github.com/moli721/hop/backend/forwarder/internal/cryptox"
	"github.com/moli721/hop/backend/forwarder/internal/ipgeo"
	"github.com/moli721/hop/backend/forwarder/internal/service"
	"github.com/moli721/hop/backend/forwarder/internal/sshx"
	"github.com/moli721/hop/backend/forwarder/internal/store"
	"github.com/moli721/hop/backend/forwarder/internal/verifier"
	"github.com/moli721/hop/backend/forwarder/internal/watcher"
)

// version is overridden at build time with -ldflags.
var version = "dev"

// Hop kills this program ten seconds after asking it to end.
const (
	requestGrace = 2 * time.Second
	routeGrace   = 4 * time.Second
	flushGrace   = 2 * time.Second
)

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "hop-forwarder:", err)
		os.Exit(1)
	}
}

func run() error {
	var (
		socket      = flag.String("socket", "", "Unix socket to listen on")
		db          = flag.String("db", "", "Hop's database")
		dataDir     = flag.String("data", "", "directory for the master key and downloaded programs")
		publicURL   = flag.String("public-url", "", "address machines and proxy clients reach Hop at")
		interval    = flag.Duration("reconcile-interval", 5*time.Minute, "how often to reconcile nodes and routes")
		sample      = flag.Duration("sample-interval", 10*time.Second, "how often to sample node metrics and per-hop liveness")
		trafficPoll = flag.Duration("traffic-interval", 20*time.Second, "how often to collect per-route byte counters")
		showVersion = flag.Bool("version", false, "print version and exit")
	)
	flag.Parse()

	if *showVersion {
		fmt.Println("hop-forwarder", version)
		return nil
	}
	if *socket == "" || *db == "" || *dataDir == "" || *publicURL == "" {
		return errors.New("--socket, --db, --data and --public-url are required")
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go func() {
		// Hop holds the other end: when it is gone, so is the reason to run.
		_, _ = io.Copy(io.Discard, os.Stdin)
		stop()
	}()

	logger := slog.New(slog.NewTextHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))
	if err := os.MkdirAll(*dataDir, 0o700); err != nil {
		return fmt.Errorf("create data directory: %w", err)
	}
	masterKey, err := cryptox.LoadMasterKey(filepath.Join(*dataDir, "master.key"))
	if err != nil {
		return err
	}
	sealer, err := cryptox.NewSealer(masterKey)
	if err != nil {
		return err
	}
	st, err := store.Open(ctx, *db)
	if err != nil {
		return err
	}
	defer st.Close()

	dialer := sshx.NewDialer(st, sealer, st, 20*time.Second)
	pool := sshx.NewPool(dialer)
	defer pool.Close()

	realmSource := applier.NewCachedRealmSource(filepath.Join(*dataDir, "realm"))
	ap := applier.New(pool, realmSource, applier.NewSingBoxSource(filepath.Join(*dataDir, "sing-box")))
	svc := service.New(st, sealer, pool, ap, verifier.New(pool), realmSource, logger)
	svc.UsePublicURL(strings.TrimRight(*publicURL, "/"))
	svc.EnableAgents(version)
	geo := ipgeo.New(filepath.Join(*dataDir, "ipgeo"))
	if err := geo.Load(); err != nil {
		logger.Warn("open address location databases", "error", err)
	}
	defer geo.Close()
	svc.UseIPGeo(geo)

	srv := api.NewServer(svc, logger)
	listener, err := listen(*socket)
	if err != nil {
		return err
	}
	w := watcher.New(watcher.Config{
		Service:         svc,
		Store:           st,
		Logger:          logger,
		Interval:        *interval,
		SampleInterval:  *sample,
		TrafficInterval: *trafficPoll,
		Notify:          srv.NotifyTelegram,
	})
	go w.Run(ctx)
	go srv.RunTelegram(ctx)

	httpServer := &http.Server{
		Handler:           srv.Handler(),
		ReadHeaderTimeout: 10 * time.Second,
		// Applying a route uploads realm to several nodes over SSH, so the
		// write timeout has to accommodate a slow chain rather than the usual
		// sub-second API call.
		WriteTimeout: 10 * time.Minute,
		IdleTimeout:  2 * time.Minute,
	}
	errCh := make(chan error, 1)
	go func() { errCh <- httpServer.Serve(listener) }()
	logger.Info("hop-forwarder ready", "socket", *socket, "version", version)

	select {
	case err := <-errCh:
		return err
	case <-ctx.Done():
		logger.Info("shutting down")
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), requestGrace)
	defer cancel()
	if httpServer.Shutdown(shutdownCtx) != nil {
		httpServer.Close() // open event streams never end by themselves
	}
	svc.CloseRouteJobs(routeGrace)
	// Agents' readings reach the database once a minute; keep the last ones
	// so the pages show them after the restart instead of the SSH sample.
	flushCtx, cancel := context.WithTimeout(context.Background(), flushGrace)
	defer cancel()
	if err := svc.FlushAgentReadings(flushCtx); err != nil {
		logger.Warn("flush agent readings", "error", err)
	}
	return nil
}

// listen opens the socket for this user only, in place of one that a killed
// process left behind.
func listen(path string) (net.Listener, error) {
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("remove old socket: %w", err)
	}
	old := syscall.Umask(0o177)
	defer syscall.Umask(old)
	return net.Listen("unix", path)
}
