package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "gateway:", err)
		os.Exit(1)
	}
}

func run(args []string) error {
	if len(args) == 0 {
		return errors.New("expected issue, rotate, revoke, or serve")
	}
	command := args[0]
	flags := flag.NewFlagSet(command, flag.ContinueOnError)
	statePath := flags.String("db", env("GATEWAY_AUTH_DB", "/data/gateway.json"), "private auth state file")
	if err := flags.Parse(args[1:]); err != nil {
		return err
	}
	store := &stateStore{path: *statePath}
	switch command {
	case "issue":
		clientID, key, err := store.issue()
		if err != nil {
			return err
		}
		fmt.Printf("Client ID: %s\nKey: %s\n", clientID, key)
		return nil
	case "rotate", "revoke":
		if flags.NArg() != 1 {
			return fmt.Errorf("%s requires a client ID", command)
		}
		key, err := store.change(flags.Arg(0), command == "rotate")
		if err != nil {
			return err
		}
		if command == "rotate" {
			fmt.Printf("Key: %s\n", key)
		} else {
			fmt.Println("Revoked.")
		}
		return nil
	case "serve":
		if flags.NArg() != 0 {
			return errors.New("serve accepts no positional arguments")
		}
		cfg, err := loadConfig()
		if err != nil {
			return err
		}
		cfg.statePath = filepath.Clean(*statePath)
		gateway, err := newGateway(cfg)
		if err != nil {
			return err
		}
		gateway.run()
		server := &http.Server{
			Addr:              fmt.Sprintf("%s:%d", cfg.listen, cfg.port),
			Handler:           gateway.handler(),
			ReadHeaderTimeout: 5 * time.Second,
			ReadTimeout:       10 * time.Second,
			WriteTimeout:      0,
			IdleTimeout:       60 * time.Second,
			MaxHeaderBytes:    32 << 10,
		}
		stopped := make(chan os.Signal, 1)
		signal.Notify(stopped, syscall.SIGINT, syscall.SIGTERM)
		errCh := make(chan error, 1)
		go func() { errCh <- server.ListenAndServe() }()
		select {
		case sig := <-stopped:
			ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
			defer cancel()
			_ = sig
			return server.Shutdown(ctx)
		case err := <-errCh:
			if errors.Is(err, http.ErrServerClosed) {
				return nil
			}
			return err
		}
	default:
		return fmt.Errorf("unknown command %q", command)
	}
}
