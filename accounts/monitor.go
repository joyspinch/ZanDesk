package main

import (
	"context"
	"encoding/json"
	"fmt"
	"html/template"
	"log"
	"net"
	"net/http"
	"runtime"
	"sync/atomic"
	"time"
)

// Process-local aggregates only. Never record URLs, addresses, identifiers or payloads.
type serviceStats struct {
	started                                               time.Time
	capacity, rate                                        int
	relay                                                 bool
	db                                                    *store
	rooms, registrations, pairs, rateDrops, fullDrops     atomic.Uint64
	relayBytes, relayPackets, requests, limited, failures atomic.Uint64
}

type report struct {
	Healthy                                                            bool
	UptimeSeconds                                                      int64
	AccountService                                                     bool
	RelayEnabled                                                       bool
	RoomSlots, RegistrationLimit                                       int
	AllocatedRooms, DirectoryRequests, Pairings, RateDrops, FullDrops  uint64
	RelayBytes, RelayPackets, AccountRequests, Throttled, ServerErrors uint64
	HeapBytes                                                          uint64
	Goroutines                                                         int
}

type statusWriter struct {
	http.ResponseWriter
	code int
}

func (w *statusWriter) WriteHeader(code int) { w.code = code; w.ResponseWriter.WriteHeader(code) }
func (s *serviceStats) observe(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		sw := &statusWriter{ResponseWriter: w, code: 200}
		s.requests.Add(1)
		next.ServeHTTP(sw, r)
		if sw.code == 429 {
			s.limited.Add(1)
		}
		if sw.code >= 500 {
			s.failures.Add(1)
		}
	})
}
func (s *serviceStats) snapshot(ctx context.Context) report {
	var memory runtime.MemStats
	runtime.ReadMemStats(&memory)
	healthy := true
	if s.db != nil {
		ctx, cancel := context.WithTimeout(ctx, time.Second)
		defer cancel()
		var value int
		healthy = s.db.db.QueryRowContext(ctx, "SELECT count(*) FROM sqlite_schema WHERE name='users'").Scan(&value) == nil && value == 1
	}
	return report{Healthy: healthy, UptimeSeconds: int64(time.Since(s.started).Seconds()), AccountService: s.db != nil, RelayEnabled: s.relay,
		RoomSlots: s.capacity, RegistrationLimit: s.rate, AllocatedRooms: s.rooms.Load(), DirectoryRequests: s.registrations.Load(), Pairings: s.pairs.Load(), RateDrops: s.rateDrops.Load(), FullDrops: s.fullDrops.Load(),
		RelayBytes: s.relayBytes.Load(), RelayPackets: s.relayPackets.Load(), AccountRequests: s.requests.Load(), Throttled: s.limited.Load(), ServerErrors: s.failures.Load(), HeapBytes: memory.HeapAlloc, Goroutines: runtime.NumGoroutine()}
}

var monitorPage = template.Must(template.New("overview").Parse(`<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="10"><title>ZanDesk · 本机监控</title>
<style>body{margin:6vh auto;padding:0 24px;max-width:920px;background:#f5f8fc;color:#1c3045;font:16px/1.6 system-ui}header{color:#13694c;font-weight:600}h1{margin:6px 0}b{font-size:26px;display:block}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:16px}section{padding:20px;border:1px solid #d9e4ef;border-radius:12px;background:white}p{color:#435d73}strong{color:#ac390d}a{color:#155baa}</style>
<header>ZanDesk Server　/　本机监控</header><h1>{{if .Healthy}}服务运行中{{else}}<strong>账号数据库检查失败</strong>{{end}}</h1>
<p>已运行 {{.UptimeSeconds}} 秒　·　账号同步{{if .AccountService}}已启用{{else}}未启用{{end}}　·　中继{{if .RelayEnabled}}已启用{{else}}未启用{{end}}</p>
<main><section>登记表占用<b>{{.AllocatedRooms}} / {{.RoomSlots}}</b>包括待清理的过期登记</section><section>登记请求<b>{{.DirectoryRequests}}</b>每秒上限 {{.RegistrationLimit}}</section><section>配对次数<b>{{.Pairings}}</b>按双方地址匹配统计</section><section>中继转发字节数<b>{{.RelayBytes}}</b>{{.RelayPackets}} 个数据包</section><section>登记限流 / 容量拒绝<b>{{.RateDrops}} / {{.FullDrops}}</b>{{if or .RateDrops .FullDrops}}<strong>请核对峰值负载</strong>{{end}}</section><section>账号请求<b>{{.AccountRequests}}</b>限流 {{.Throttled}} 次 · 服务错误 {{.ServerErrors}} 次</section><section>Go 堆内存（字节）<b>{{.HeapBytes}}</b>协程 {{.Goroutines}} 个</section></main>
<p>累计数自本次启动起算，每 10 秒刷新。<a href="/metrics">查看 JSON</a></p></html>`))

func (s *serviceStats) handler(address string) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
		if r.Host != address || r.Method != "GET" || r.URL.RawQuery != "" || (r.URL.Path != "/" && r.URL.Path != "/healthz" && r.URL.Path != "/metrics") {
			http.NotFound(w, r)
			return
		}
		state := s.snapshot(r.Context())
		switch r.URL.Path {
		case "/":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_ = monitorPage.Execute(w, state)
		case "/metrics":
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(state)
		case "/healthz":
			if !state.Healthy {
				http.Error(w, "unavailable", 503)
				return
			}
			fmt.Fprintln(w, "ok")
		}
	})
}
func (s *serviceStats) listen(port int) (*http.Server, error) {
	address := fmt.Sprintf("127.0.0.1:%d", port)
	ln, err := net.Listen("tcp4", address)
	if err != nil {
		return nil, err
	}
	srv := &http.Server{Handler: s.handler(address), ReadTimeout: 3 * time.Second, WriteTimeout: 4 * time.Second, IdleTimeout: 15 * time.Second, MaxHeaderBytes: 4096}
	go func() {
		if err := srv.Serve(ln); err != nil && err != http.ErrServerClosed {
			log.Printf("Local monitor stopped: %v", err)
		}
	}()
	log.Print("Local monitor http://", address)
	return srv, nil
}
