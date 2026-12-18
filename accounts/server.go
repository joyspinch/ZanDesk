package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"time"
)

type settings struct {
	MonitorPort       int    `json:"monitorPort"`
	DisableRelay      bool   `json:"disableRelay"`
	Host              string `json:"host"`
	Port              int    `json:"port"`
	TLSIP             string `json:"tlsIP"`
	MaxRooms          int    `json:"maxRooms"`
	RequestsPerSecond int    `json:"requestsPerSecond"`
	InviteSeconds     int    `json:"inviteSeconds"`
	PairSeconds       int    `json:"pairSeconds"`
}

func readSettings(data []byte) (settings, error) {
	var cfg settings
	if !json.Valid(data) {
		return cfg, errors.New("Malformed JSON")
	}
	if err := json.Unmarshal(data, &cfg); err != nil {
		var bad *json.UnmarshalTypeError
		if errors.As(err, &bad) && bad.Field != "host" {
			return cfg, fmt.Errorf("Invalid config: %s", bad.Field)
		}
		return cfg, errors.New("Invalid bind address")
	}
	if cfg.MonitorPort < 0 || cfg.MonitorPort > 65535 || (cfg.MonitorPort != 0 && cfg.MonitorPort == cfg.Port) {
		return cfg, errors.New("Invalid config: monitorPort")
	}
	ip, err := netip.ParseAddr(cfg.Host)
	if err != nil || !ip.Is4() {
		return cfg, errors.New("Invalid bind address")
	}
	if cfg.TLSIP != "" {
		ip, err := netip.ParseAddr(cfg.TLSIP)
		if err != nil || !ip.Is4() || !(ip.IsGlobalUnicast() || ip.IsLoopback()) {
			return cfg, errors.New("Invalid config: tlsIP must be a client-facing IPv4 address")
		}
	}
	for _, v := range []struct {
		name       string
		value, max int
	}{
		{"port", cfg.Port, 65535}, {"maxRooms", cfg.MaxRooms, 65536}, {"requestsPerSecond", cfg.RequestsPerSecond, 100000},
		{"inviteSeconds", cfg.InviteSeconds, 3600}, {"pairSeconds", cfg.PairSeconds, 60},
	} {
		if v.value < 1 || v.value > v.max {
			return cfg, fmt.Errorf("Invalid config: %s must be between 1 and %d", v.name, v.max)
		}
	}
	return cfg, nil
}

func loadSettings(exeDir string) (settings, string, error) {
	cwd, err := os.Getwd()
	if err != nil {
		return settings{}, "", err
	}
	for _, dir := range []string{cwd, exeDir} {
		for _, name := range []string{"server.json", "app.json"} {
			path := filepath.Join(dir, "config", name)
			data, err := os.ReadFile(path)
			if os.IsNotExist(err) {
				continue
			}
			if err != nil {
				return settings{}, dir, err
			}
			cfg, err := readSettings(data)
			if err != nil {
				return cfg, dir, fmt.Errorf("Configuration %s: %w", path, err)
			}
			return cfg, dir, nil
		}
	}
	return settings{Host: "127.0.0.1", Port: 8765, MaxRooms: 1024, RequestsPerSecond: 4000, InviteSeconds: 300, PairSeconds: 20}, exeDir, nil
}

func run(exeDir string) error {
	cfg, base, err := loadSettings(exeDir)
	if err != nil {
		return err
	}
	address := fmt.Sprintf("%s:%d", cfg.Host, cfg.Port)
	udp, err := listenDirectory(address)
	if err != nil {
		return err
	}
	defer udp.Close()
	secure, err := serverTLS(base, cfg)
	if err != nil {
		return fmt.Errorf("HTTPS certificate: %w", err)
	}
	stats := &serviceStats{started: time.Now(), capacity: cfg.MaxRooms, rate: cfg.RequestsPerSecond, relay: !cfg.DisableRelay}
	if secure == nil {
		if cfg.MonitorPort > 0 {
			monitor, err := stats.listen(cfg.MonitorPort)
			if err != nil {
				return err
			}
			defer monitor.Close()
		}
		log.Print("HTTPS sync disabled: configure tlsIP or install fullchain.pem and privkey.pem")
		log.Print("ZanDesk UDP ", address)
		return serveDirectory(udp, cfg, stats)
	}
	tcp, err := net.Listen("tcp4", address)
	if err != nil {
		return err
	}
	defer tcp.Close()
	folder := filepath.Join(base, "data")
	if err = os.MkdirAll(folder, 0700); err != nil {
		return err
	}
	path := filepath.Join(folder, "ZanDesk.db")
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return err
	}
	f.Close()
	db, err := openStore(path)
	if err != nil {
		return err
	}
	defer db.db.Close()
	stats.db = db
	if cfg.MonitorPort > 0 {
		monitor, err := stats.listen(cfg.MonitorPort)
		if err != nil {
			return err
		}
		defer monitor.Close()
	}
	srv := http.Server{Handler: stats.observe(newAPI(db)), ReadTimeout: 8 * time.Second, WriteTimeout: 15 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 8192, TLSConfig: secure}
	defer srv.Close()
	log.Print("ZanDesk UDP ", address, " + HTTPS ", address)
	done := make(chan error, 1)
	go func() { done <- srv.ServeTLS(tcp, "", "") }()
	go func() { done <- serveDirectory(udp, cfg, stats) }()
	return <-done
}

func main() {
	exe, err := os.Executable()
	if err != nil {
		log.Fatal(err)
	}
	dir := filepath.Dir(exe)
	if err = run(dir); err != nil {
		msg := fmt.Sprintf("ZanDeskServer startup failed: %v\n", err)
		fmt.Fprint(os.Stderr, msg)
		for _, base := range []string{dir, os.TempDir()} {
			if os.WriteFile(filepath.Join(base, "ZanDeskServer.error.log"), []byte(msg), 0600) == nil {
				break
			}
		}
		os.Exit(1)
	}
}
