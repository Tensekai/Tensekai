// A closed-loop HTTP benchmark. Stop starting requests at the window boundary,
// but measure and validate every response, including in-flight work at cutoff.
package main

import (
	"bytes"
	"fmt"
	"io"
	"net/http"
	"os"
	"sort"
	"strconv"
	"sync"
	"time"
)

type result struct {
	latency []int64
	bad     int
	first   string
}

func bench(client *http.Client, url, method string, expected []byte, parallel int, window time.Duration) ([]int64, int, time.Duration, string) {
	start := time.Now()
	deadline := start.Add(window)
	var group sync.WaitGroup
	results := make([]result, parallel)
	for i := range results {
		group.Add(1)
		go func(r *result) {
			defer group.Done()
			for time.Now().Before(deadline) {
				requestStart := time.Now()
				req, err := http.NewRequest(method, url, nil)
				var detail string
				if err != nil {
					detail = err.Error()
				} else {
					resp, err := client.Do(req)
					if err != nil {
						detail = err.Error()
					} else {
						data, readErr := io.ReadAll(io.LimitReader(resp.Body, (1<<20)+1))
						resp.Body.Close()
						if readErr != nil {
							detail = readErr.Error()
						} else if resp.StatusCode != 200 || !bytes.Equal(data, expected) {
							detail = fmt.Sprintf("HTTP %d with %d bytes; expected HTTP 200 with %d bytes", resp.StatusCode, len(data), len(expected))
						}
					}
				}
				r.latency = append(r.latency, time.Since(requestStart).Microseconds())
				if detail != "" {
					r.bad++
					if r.first == "" {
						r.first = detail
					}
				}
			}
		}(&results[i])
	}
	group.Wait()
	elapsed := time.Since(start)
	var all []int64
	bad, first := 0, ""
	for _, r := range results {
		all = append(all, r.latency...)
		bad += r.bad
		if first == "" {
			first = r.first
		}
	}
	sort.Slice(all, func(i, j int) bool { return all[i] < all[j] })
	return all, bad, elapsed, first
}

func main() {
	expectedFile := len(os.Args) > 1 && os.Args[1] == "--expected-file"
	if expectedFile {
		os.Args = os.Args[1:]
	}
	if len(os.Args) != 6 {
		fmt.Fprintln(os.Stderr, "usage: drained-http [--expected-file] URL METHOD EXPECTED CONCURRENCY SECONDS")
		os.Exit(2)
	}
	expected := []byte(os.Args[3])
	if expectedFile {
		var err error
		expected, err = os.ReadFile(os.Args[3])
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
	}
	parallel, err := strconv.Atoi(os.Args[4])
	window, err2 := time.ParseDuration(os.Args[5] + "s")
	if err != nil || err2 != nil || parallel < 1 || parallel > 1024 || window <= 0 {
		fmt.Fprintln(os.Stderr, "invalid load parameters")
		os.Exit(2)
	}
	transport := &http.Transport{MaxIdleConns: parallel, MaxIdleConnsPerHost: parallel, MaxConnsPerHost: parallel, DisableCompression: true}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, Timeout: 10 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	lat, bad, elapsed, first := bench(client, os.Args[1], os.Args[2], expected, parallel, window)
	if len(lat) == 0 {
		fmt.Fprintln(os.Stderr, "no requests completed")
		os.Exit(1)
	}
	percentile := func(n int) int64 { return lat[(n*len(lat)+99)/100-1] }
	fmt.Printf("BENCH_METRIC requests=%d checked=%d bad=%d duration_us=%d p50_us=%d p95_us=%d p99_us=%d\n", len(lat), len(lat), bad, elapsed.Microseconds(), percentile(50), percentile(95), percentile(99))
	if bad > 0 {
		fmt.Fprintln(os.Stderr, first)
	}
}
