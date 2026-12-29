// Benchmark client in Go (pgx v5) for the ERP/banking PostgreSQL workload.
// Contract: docs/CONTRATO.md, docs/PLANO.md, docs/CUSTO.md. Same logic as the Java client.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"runtime"
	"runtime/debug"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5"
)

// ---------- configuration ----------

type config struct {
	dsn    string
	sqlDir string
	scale  int64
	mode   string
	rate   int64
	out    string
	warm   int64
}

var cfg config
var ctx = context.Background()
var ops map[string]string // operation name -> SQL text
var schemaSQL string
var conns []*pgx.Conn
var stdin = bufio.NewReader(os.Stdin)
var results = &runResult{Phases: []*phaseResult{}, Validations: map[string]interface{}{}}
var mixedPattern = []string{"profile", "portfolio", "profile", "issue", "profile", "portfolio", "profile", "transfer", "profile", "edit"}
var expectedRows = map[string]int{"profile": 1, "portfolio": 20, "report": 10, "issue": 1, "settle": 1, "transfer": 2, "edit": 1}

type runResult struct {
	Lang        string                 `json:"lang"`
	Runtime     string                 `json:"runtime"`
	Driver      string                 `json:"driver"`
	Server      string                 `json:"server"`
	Mode        string                 `json:"mode"`
	Scale       int64                  `json:"scale"`
	Rate        int64                  `json:"rate"`
	Flags       string                 `json:"flags"`
	Started     string                 `json:"started"`
	Phases      []*phaseResult         `json:"phases"`
	Validations map[string]interface{} `json:"validations"`
	Error       string                 `json:"error,omitempty"`
}

type phaseResult struct {
	Name       string           `json:"name"`
	Kind       string           `json:"kind"` // import | closed | open
	Warm       bool             `json:"warm"`
	Workers    int              `json:"workers"`
	Ops        int64            `json:"ops"`
	Rows       int64            `json:"rows"`
	Errors     int64            `json:"errors"`
	HashSum    int64            `json:"hash_sum"`
	ElapsedNs  int64            `json:"elapsed_ns"`
	OpsPerS    float64          `json:"ops_per_s"`
	MeanUs     float64          `json:"mean_us"`
	MaxUs      int64            `json:"max_us"`
	P50Us      int64            `json:"p50_us"`
	P95Us      int64            `json:"p95_us"`
	P99Us      int64            `json:"p99_us"`
	SlowGe100  int64            `json:"slow_ge_100ms"`
	Rate       int64            `json:"rate,omitempty"`
	TargetS    float64          `json:"target_s,omitempty"`
	Late       int64            `json:"late_dispatch,omitempty"`
	Offset     int64            `json:"offset"`
	WalBytes   int64            `json:"wal_bytes"`
	BlksRead   int64            `json:"blks_read"`
	BlksHit    int64            `json:"blks_hit"`
	AppCpuS    float64          `json:"app_cpu_s"` // self-reported rusage delta
	Hist       map[string]int64 `json:"hist"`
	ByOp       map[string]*opAgg `json:"by_op,omitempty"`
}

type opAgg struct {
	Ops   int64 `json:"ops"`
	P50Us int64 `json:"p50_us"`
	P99Us int64 `json:"p99_us"`
	MaxUs int64 `json:"max_us"`
	MeanUs float64 `json:"mean_us"`
}

// ---------- utilities ----------

func fail(format string, a ...interface{}) {
	msg := fmt.Sprintf(format, a...)
	results.Error = msg
	writeResults()
	fmt.Fprintln(os.Stderr, "FATAL: "+msg)
	os.Exit(2)
}

func writeResults() {
	b, _ := json.MarshalIndent(results, "", " ")
	if err := os.WriteFile(cfg.out, b, 0o644); err != nil {
		fmt.Fprintln(os.Stderr, err)
	}
}

// mark prints an event line for the orchestrator and waits for its acknowledgement
// so that external CPU/RSS/disk snapshots bracket the measured window exactly.
func mark(ev, phase string, meta map[string]interface{}) {
	m := map[string]interface{}{"ev": ev, "phase": phase, "t": time.Now().UnixNano()}
	for k, v := range meta {
		m[k] = v
	}
	b, _ := json.Marshal(m)
	fmt.Println(string(b))
	os.Stdout.Sync()
	if _, err := stdin.ReadString('\n'); err != nil {
		fail("orchestrator handshake failed: %v", err)
	}
}

func cpuSeconds() float64 {
	var ru syscall.Rusage
	syscall.Getrusage(syscall.RUSAGE_SELF, &ru)
	return float64(ru.Utime.Sec) + float64(ru.Utime.Usec)/1e6 + float64(ru.Stime.Sec) + float64(ru.Stime.Usec)/1e6
}

func loadSQL() {
	b, err := os.ReadFile(cfg.sqlDir + "/schema.sql")
	if err != nil {
		fail("%v", err)
	}
	schemaSQL = string(b)
	b, err = os.ReadFile(cfg.sqlDir + "/operations.sql")
	if err != nil {
		fail("%v", err)
	}
	ops = map[string]string{}
	name := ""
	var buf strings.Builder
	flush := func() {
		if name != "" {
			ops[name] = strings.TrimSpace(buf.String())
		}
		buf.Reset()
	}
	for _, line := range strings.Split(string(b), "\n") {
		if strings.HasPrefix(line, "-- ") {
			flush()
			name = strings.TrimSpace(line[3:])
			continue
		}
		buf.WriteString(line)
		buf.WriteString("\n")
	}
	flush()
	for k := range expectedRows {
		if _, ok := ops[k]; !ok {
			fail("missing operation %s in operations.sql", k)
		}
	}
}

func connect(n int) {
	for len(conns) < n {
		c, err := pgx.Connect(ctx, cfg.dsn)
		if err != nil {
			fail("connect: %v", err)
		}
		conns = append(conns, c)
	}
}

func exec0(c *pgx.Conn, sql string) {
	if _, err := c.Exec(ctx, sql); err != nil {
		fail("exec %q: %v", sql, err)
	}
}

func queryString(c *pgx.Conn, sql string, args ...interface{}) string {
	var s string
	if err := c.QueryRow(ctx, sql, args...).Scan(&s); err != nil {
		fail("query %q: %v", sql, err)
	}
	return s
}

func queryInt(c *pgx.Conn, sql string, args ...interface{}) int64 {
	var v int64
	if err := c.QueryRow(ctx, sql, args...).Scan(&v); err != nil {
		fail("query %q: %v", sql, err)
	}
	return v
}

// ---------- schema and import ----------

func recreateSchema() {
	c := conns[0]
	exec0(c, schemaSQL)
	exec0(c, "CHECKPOINT")
}

type rowGen struct {
	i, n int64
	buf  []byte
	pos  int
}

func (g *rowGen) Read(p []byte) (int, error) {
	if g.pos >= len(g.buf) {
		if g.i > g.n {
			return 0, io.EOF
		}
		g.buf = g.buf[:0]
		for r := 0; r < 256 && g.i <= g.n; r++ {
			g.buf = appendRow(g.buf, g.i)
			g.i++
		}
		g.pos = 0
	}
	k := copy(p, g.buf[g.pos:])
	g.pos += k
	return k, nil
}

func appendRow(b []byte, i int64) []byte {
	w := func(s string) { b = append(b, s...); b = append(b, '\t') }
	wi := func(v int64) { b = fmt.Appendf(b, "%d\t", v) }
	wb := func(v bool) {
		if v {
			b = append(b, 't', '\t')
		} else {
			b = append(b, 'f', '\t')
		}
	}
	wi(i)                                // id
	wi(i % 100)                          // tenant
	w("Cliente " + itoa(i))              // name
	w("c" + itoa(i) + "@erp.test")       // email
	w("DOC" + itoa(i))                   // document
	w("5511" + itoa(10000000+i))         // phone
	w("Cidade " + itoa(i%300))           // city
	if i%2 == 0 {                        // state
		w("SP")
	} else {
		w("SC")
	}
	wi(10000000 + i)                     // postcode
	w("Rua " + itoa(i%900))              // street
	wi(i % 500)                          // house_no
	w("BR")                              // country
	b = fmt.Appendf(b, "1985-05-%d\t", 1+i%28) // birth
	b = fmt.Appendf(b, "2025-03-%d\t", 1+i%28) // registered
	if i%7 == 0 {                        // status
		w("pending")
	} else {
		w("active")
	}
	w("S" + itoa(i%13))                  // segment
	wb(i%2 == 0)                         // consent
	w("BRL")                             // currency
	wi(50000 + i%800000)                 // credit_cents
	wi(10000000)                         // balance
	wi(i % 10)                           // risk
	b = fmt.Appendf(b, "%d.25\t", i%900) // rating
	wi(i % 60)                           // branch
	w("AC" + itoa(i))                    // account
	w("P" + itoa(i%4))                   // plan
	wi(i % 95)                           // manager
	wi(i % 1200)                         // employees
	wi(i * 103)                          // revenue
	b = fmt.Appendf(b, "{\"channel\":%d}\t", i%5) // metadata
	w("Cadastro sintético " + itoa(i))   // note
	wi(0)                                // revision
	if i%7 != 0 {                        // active (last column, LF instead of TAB)
		b = append(b, 't', '\n')
	} else {
		b = append(b, 'f', '\n')
	}
	return b
}

func itoa(v int64) string { return fmt.Sprintf("%d", v) }

const copySQL = "COPY customer(id,tenant,name,email,document,phone,city,state,postcode,street,house_no,country,birth,registered,status,segment,consent,currency,credit_cents,balance,risk,rating,branch,account,plan,manager,employees,revenue,metadata,note,revision,active) FROM STDIN"

// importCustomers generates N rows and streams them through one COPY text stream in one transaction.
// Generation, transfer and commit are all inside the timed window.
func importCustomers(n int64, warm bool) {
	name := "import"
	if warm {
		name = "warm:import"
	}
	c := conns[0]
	snap := dbSnapshot(c)
	mark("start", name, map[string]interface{}{"ops": n, "warm": warm})
	cpu0 := cpuSeconds()
	t0 := time.Now()
	tx, err := c.Begin(ctx)
	if err != nil {
		fail("begin: %v", err)
	}
	gen := &rowGen{i: 1, n: n, buf: make([]byte, 0, 256*400)}
	res, err := c.PgConn().CopyFrom(ctx, gen, copySQL)
	if err != nil {
		fail("copy: %v", err)
	}
	if err := tx.Commit(ctx); err != nil {
		fail("commit: %v", err)
	}
	elapsed := time.Since(t0)
	cpu1 := cpuSeconds()
	mark("end", name, nil)
	if res.RowsAffected() != n {
		fail("copy rows %d != %d", res.RowsAffected(), n)
	}
	pr := &phaseResult{Name: name, Kind: "import", Warm: warm, Workers: 1, Ops: n, Rows: n,
		ElapsedNs: elapsed.Nanoseconds(), OpsPerS: float64(n) / elapsed.Seconds(), AppCpuS: cpu1 - cpu0, Hist: map[string]int64{}}
	pr.MeanUs = float64(elapsed.Microseconds())
	pr.MaxUs = elapsed.Microseconds()
	pr.P50Us, pr.P95Us, pr.P99Us = pr.MaxUs, pr.MaxUs, pr.MaxUs
	finishDbSnapshot(c, snap, pr)
	results.Phases = append(results.Phases, pr)
	writeResults()
	// outside the timed window: statistics and checkpoint
	exec0(c, "ANALYZE customer")
	exec0(c, "ANALYZE invoice")
	exec0(c, "ANALYZE ledger")
	exec0(c, "ANALYZE receipt")
	exec0(c, "CHECKPOINT")
}

// ---------- database counters ----------

type dbSnap struct {
	wal, read, hit int64
}

func dbSnapshot(c *pgx.Conn) dbSnap {
	var s dbSnap
	err := c.QueryRow(ctx, "SELECT (pg_current_wal_lsn()-'0/0'::pg_lsn)::bigint, d.blks_read, d.blks_hit FROM pg_stat_database d WHERE d.datname=current_database()").Scan(&s.wal, &s.read, &s.hit)
	if err != nil {
		fail("snapshot: %v", err)
	}
	return s
}

func finishDbSnapshot(c *pgx.Conn, s dbSnap, pr *phaseResult) {
	// force the stats of every session to be flushed before reading cumulative counters
	for _, cc := range conns {
		if _, err := cc.Exec(ctx, "SELECT pg_stat_force_next_flush()"); err != nil {
			fail("flush: %v", err)
		}
	}
	time.Sleep(20 * time.Millisecond)
	e := dbSnapshot(c)
	pr.WalBytes = e.wal - s.wal
	pr.BlksRead = e.read - s.read
	pr.BlksHit = e.hit - s.hit
}

// ---------- operations ----------

func params(op string, i, n int64, mixed bool) []int64 {
	a := 1 + (2030+104729*i)%n
	k := i + 1
	if mixed {
		k = 1000001 + i
	}
	switch op {
	case "profile", "edit":
		return []int64{a}
	case "portfolio":
		return []int64{a, min64(a, n-2000)}
	case "report":
		b := min64(a, n-999)
		return []int64{b, b + 999}
	case "issue":
		return []int64{a, k, a, a}
	case "settle":
		return []int64{k}
	case "transfer":
		return []int64{a, 1 + (a+96)%n, k, 1 + a%5000}
	}
	panic(op)
}

func min64(a, b int64) int64 {
	if a < b {
		return a
	}
	return b
}

const hashMod = int64(2147483648)

// runOp executes one operation, consumes every row and returns (rows, hash sum).
func runOp(c *pgx.Conn, op string, p []int64) (int, int64, error) {
	args := make([]interface{}, len(p))
	for i, v := range p {
		args[i] = v
	}
	rows, err := c.Query(ctx, ops[op], args...)
	if err != nil {
		return 0, 0, err
	}
	defer rows.Close()
	var count int
	var sum int64
	var h int64
	var s string
	for rows.Next() {
		if err := rows.Scan(&h, &s); err != nil {
			return count, sum, err
		}
		for _, ch := range s {
			h = ((31*h+int64(ch))%hashMod + hashMod) % hashMod
		}
		sum += h
		count++
	}
	if err := rows.Err(); err != nil {
		return count, sum, err
	}
	return count, sum, nil
}

// ---------- latency statistics ----------

func histKey(us int64) string {
	var step int64
	switch {
	case us < 1000:
		step = 10
	case us < 10000:
		step = 100
	case us < 100000:
		step = 1000
	case us < 1000000:
		step = 10000
	default:
		step = 100000
	}
	return itoa((us/step + 1) * step)
}

func summarize(pr *phaseResult, lat []int64, opsOf []uint8, opNames []string) {
	n := int64(len(lat))
	pr.Ops = n
	pr.Hist = map[string]int64{}
	if n == 0 {
		return
	}
	// per-operation aggregates (for mixed phases)
	if opsOf != nil {
		groups := map[string][]int64{}
		for idx, v := range lat {
			name := opNames[opsOf[idx]]
			groups[name] = append(groups[name], v)
		}
		pr.ByOp = map[string]*opAgg{}
		for name, g := range groups {
			sort.Slice(g, func(a, b int) bool { return g[a] < g[b] })
			var sum int64
			for _, v := range g {
				sum += v
			}
			pr.ByOp[name] = &opAgg{Ops: int64(len(g)), P50Us: pct(g, 50), P99Us: pct(g, 99), MaxUs: g[len(g)-1], MeanUs: float64(sum) / float64(len(g))}
		}
	}
	var sum int64
	for _, v := range lat {
		sum += v
		pr.Hist[histKey(v)]++
		if v >= 100000 {
			pr.SlowGe100++
		}
	}
	sorted := make([]int64, n)
	copy(sorted, lat)
	sort.Slice(sorted, func(a, b int) bool { return sorted[a] < sorted[b] })
	pr.MeanUs = float64(sum) / float64(n)
	pr.MaxUs = sorted[n-1]
	pr.P50Us = pct(sorted, 50)
	pr.P95Us = pct(sorted, 95)
	pr.P99Us = pct(sorted, 99)
}

// pct uses the upper-rank (nearest-rank) definition: value at ceil(p/100*n), 1-based.
func pct(sorted []int64, p int) int64 {
	n := int64(len(sorted))
	r := (int64(p)*n + 99) / 100
	if r < 1 {
		r = 1
	}
	return sorted[r-1]
}

// ---------- closed-loop phases ----------

type opSelector func(i int64) (op string, p []int64)

func singleOp(op string, n int64) opSelector {
	return func(i int64) (string, []int64) { return op, params(op, i, n, false) }
}

func mixedOp(n int64) opSelector {
	return func(i int64) (string, []int64) {
		op := mixedPattern[i%10]
		return op, params(op, i, n, true)
	}
}

// runClosed executes `total` operations with W workers; worker w handles local indexes j = w, w+W, ...; i = j + offset.
func runClosed(name string, warm bool, W int, total int64, offset int64, sel opSelector, mixed bool) *phaseResult {
	connect(W)
	type wres struct {
		lat   []int64
		opsOf []uint8
		rows  int64
		hash  int64
		errs  int64
		err   error
		end   time.Time
	}
	res := make([]wres, W)
	start := make(chan struct{})
	var wg sync.WaitGroup
	opIdx := map[string]uint8{}
	opNames := []string{}
	for _, o := range []string{"profile", "portfolio", "report", "issue", "settle", "transfer", "edit"} {
		opIdx[o] = uint8(len(opNames))
		opNames = append(opNames, o)
	}
	for w := 0; w < W; w++ {
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			c := conns[w]
			r := &res[w]
			r.lat = make([]int64, 0, total/int64(W)+1)
			if mixed {
				r.opsOf = make([]uint8, 0, total/int64(W)+1)
			}
			<-start
			for j := int64(w); j < total; j += int64(W) {
				op, p := sel(j + offset)
				t0 := time.Now()
				rows, h, err := runOp(c, op, p)
				d := time.Since(t0).Microseconds()
				if err != nil {
					r.err = fmt.Errorf("%s i=%d: %v", op, j+offset, err)
					r.errs++
					return
				}
				if rows != expectedRows[op] {
					r.err = fmt.Errorf("%s i=%d: rows %d != %d", op, j+offset, rows, expectedRows[op])
					r.errs++
					return
				}
				r.lat = append(r.lat, d)
				if mixed {
					r.opsOf = append(r.opsOf, opIdx[op])
				}
				r.rows += int64(rows)
				r.hash += h
			}
			r.end = time.Now()
		}(w)
	}
	snap := dbSnapshot(conns[0])
	mark("start", name, map[string]interface{}{"ops": total, "workers": W, "warm": warm})
	cpu0 := cpuSeconds()
	t0 := time.Now()
	close(start)
	wg.Wait()
	var last time.Time
	for _, r := range res {
		if r.end.After(last) {
			last = r.end
		}
	}
	elapsed := last.Sub(t0)
	cpu1 := cpuSeconds()
	mark("end", name, nil)
	pr := &phaseResult{Name: name, Kind: "closed", Warm: warm, Workers: W, Offset: offset, ElapsedNs: elapsed.Nanoseconds(), AppCpuS: cpu1 - cpu0}
	var all []int64
	var allOps []uint8
	for _, r := range res {
		if r.err != nil {
			pr.Errors += r.errs
			results.Phases = append(results.Phases, pr)
			fail("phase %s: %v", name, r.err)
		}
		all = append(all, r.lat...)
		if mixed {
			allOps = append(allOps, r.opsOf...)
		}
		pr.Rows += r.rows
		pr.HashSum += r.hash
	}
	if !mixed {
		allOps = nil
	}
	summarize(pr, all, allOps, opNames)
	pr.OpsPerS = float64(pr.Ops) / elapsed.Seconds()
	finishDbSnapshot(conns[0], snap, pr)
	results.Phases = append(results.Phases, pr)
	writeResults()
	return pr
}

// ---------- open-loop phases ----------

// runOpen submits `rate` ops/s for `dur` seconds with W workers and scheduled arrivals (start + j/rate).
// Latency is measured from the scheduled arrival; late dispatches are sent immediately. All requests are drained.
func runOpen(name string, W int, rate int64, dur float64, offset int64, sel opSelector, mixed bool) *phaseResult {
	connect(W)
	total := int64(float64(rate) * dur)
	type wres struct {
		lat   []int64
		opsOf []uint8
		rows  int64
		hash  int64
		late  int64
		err   error
		end   time.Time
	}
	res := make([]wres, W)
	var counter int64 = -1
	start := make(chan struct{})
	var wg sync.WaitGroup
	var t0 time.Time
	opIdx := map[string]uint8{}
	opNames := []string{}
	for _, o := range []string{"profile", "portfolio", "report", "issue", "settle", "transfer", "edit"} {
		opIdx[o] = uint8(len(opNames))
		opNames = append(opNames, o)
	}
	interval := float64(time.Second) / float64(rate)
	for w := 0; w < W; w++ {
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			c := conns[w]
			r := &res[w]
			r.lat = make([]int64, 0, total/int64(W)+16)
			if mixed {
				r.opsOf = make([]uint8, 0, total/int64(W)+16)
			}
			<-start
			for {
				j := atomic.AddInt64(&counter, 1)
				if j >= total {
					break
				}
				sched := t0.Add(time.Duration(float64(j) * interval))
				now := time.Now()
				if sched.After(now) {
					time.Sleep(sched.Sub(now))
				} else {
					r.late++
				}
				op, p := sel(j + offset)
				rows, h, err := runOp(c, op, p)
				d := time.Since(sched).Microseconds()
				if err != nil {
					r.err = fmt.Errorf("%s i=%d: %v", op, j+offset, err)
					return
				}
				if rows != expectedRows[op] {
					r.err = fmt.Errorf("%s i=%d: rows %d != %d", op, j+offset, rows, expectedRows[op])
					return
				}
				r.lat = append(r.lat, d)
				if mixed {
					r.opsOf = append(r.opsOf, opIdx[op])
				}
				r.rows += int64(rows)
				r.hash += h
			}
			r.end = time.Now()
		}(w)
	}
	snap := dbSnapshot(conns[0])
	mark("start", name, map[string]interface{}{"ops": total, "workers": W, "rate": rate, "target_s": dur})
	cpu0 := cpuSeconds()
	t0 = time.Now()
	close(start)
	wg.Wait()
	var last time.Time
	for _, r := range res {
		if r.end.After(last) {
			last = r.end
		}
	}
	elapsed := last.Sub(t0)
	cpu1 := cpuSeconds()
	mark("end", name, nil)
	pr := &phaseResult{Name: name, Kind: "open", Workers: W, Rate: rate, TargetS: dur, Offset: offset, ElapsedNs: elapsed.Nanoseconds(), AppCpuS: cpu1 - cpu0}
	var all []int64
	var allOps []uint8
	for _, r := range res {
		if r.err != nil {
			pr.Errors++
			results.Phases = append(results.Phases, pr)
			fail("phase %s: %v", name, r.err)
		}
		all = append(all, r.lat...)
		if mixed {
			allOps = append(allOps, r.opsOf...)
		}
		pr.Rows += r.rows
		pr.HashSum += r.hash
		pr.Late += r.late
	}
	if !mixed {
		allOps = nil
	}
	summarize(pr, all, allOps, opNames)
	pr.OpsPerS = float64(pr.Ops) / elapsed.Seconds()
	finishDbSnapshot(conns[0], snap, pr)
	results.Phases = append(results.Phases, pr)
	writeResults()
	return pr
}

// ---------- validations ----------

func validate(tag string, n int64, expectInvoices, expectReceipts, expectRevisions, expectLedger int64) {
	c := conns[0]
	v := map[string]interface{}{}
	v["customer_hash"] = queryString(c, "SELECT coalesce(sum(hash_record_extended(c,2030)),0)::text FROM customer c")
	v["invoice_hash"] = queryString(c, "SELECT coalesce(sum(hash_record_extended(i,2030)),0)::text FROM invoice i")
	v["receipt_hash"] = queryString(c, "SELECT coalesce(sum(hash_record_extended(r,2030)),0)::text FROM receipt r")
	v["ledger_hash"] = queryString(c, "SELECT coalesce(sum(hash_record_extended(l,2030)),0)::text FROM ledger l")
	v["customers"] = queryInt(c, "SELECT count(*) FROM customer")
	v["invoices"] = queryInt(c, "SELECT count(*) FROM invoice")
	v["receipts"] = queryInt(c, "SELECT count(*) FROM receipt")
	v["ledger_rows"] = queryInt(c, "SELECT count(*) FROM ledger")
	v["revisions"] = queryInt(c, "SELECT coalesce(sum(revision),0) FROM customer")
	v["balance_total"] = queryInt(c, "SELECT sum(balance) FROM customer")
	v["ledger_delta_total"] = queryInt(c, "SELECT coalesce(sum(delta),0) FROM ledger")
	v["unbalanced_tx"] = queryInt(c, "SELECT count(*) FROM (SELECT tx FROM ledger GROUP BY tx HAVING sum(delta)<>0 OR count(*)<>2) x")
	v["unreconciled_accounts"] = queryInt(c, "SELECT count(*) FROM customer c LEFT JOIN (SELECT customer_id,sum(delta) d FROM ledger GROUP BY 1) l ON l.customer_id=c.id WHERE c.balance<>10000000+coalesce(l.d,0)")
	v["receipts_mismatch"] = queryInt(c, "SELECT count(*) FROM receipt r JOIN invoice i ON i.id=r.invoice_id WHERE NOT i.paid OR i.cents<>r.cents")
	v["paid_without_receipt"] = queryInt(c, "SELECT count(*) FROM invoice i WHERE i.paid AND NOT EXISTS(SELECT 1 FROM receipt r WHERE r.invoice_id=i.id)")
	v["expected"] = map[string]int64{"invoices": expectInvoices, "receipts": expectReceipts, "revisions": expectRevisions, "ledger_rows": expectLedger}
	ok := v["customers"].(int64) == n && v["unbalanced_tx"].(int64) == 0 && v["unreconciled_accounts"].(int64) == 0 &&
		v["receipts_mismatch"].(int64) == 0 && v["paid_without_receipt"].(int64) == 0 &&
		v["balance_total"].(int64) == n*10000000 && v["ledger_delta_total"].(int64) == 0 &&
		v["invoices"].(int64) == expectInvoices && v["receipts"].(int64) == expectReceipts &&
		v["revisions"].(int64) == expectRevisions && v["ledger_rows"].(int64) == expectLedger

	// negative tests: must not change state
	before := v["customer_hash"].(string) + "|" + v["ledger_hash"].(string)
	neg := map[string]interface{}{}
	// 1) duplicate key with the same participants as transfer i=0 (tx=1)
	p := params("transfer", 0, n, false)
	_, _, err := runOp(c, "transfer", p)
	neg["duplicate_key_rejected"] = err != nil && strings.Contains(err.Error(), "23505")
	// 2) withdrawal above balance
	_, _, err = runOp(c, "transfer", []int64{p[0], p[1], 999999999, 1000000000000})
	neg["overdraft_rejected"] = err != nil && strings.Contains(err.Error(), "23514")
	// 3) missing destination account
	rows, _, err := runOp(c, "transfer", []int64{p[0], n + 1000000, 999999998, 1})
	neg["missing_account_no_rows"] = err == nil && rows == 0
	// 4) settling an already settled invoice is a no-op
	rows, _, err = runOp(c, "settle", []int64{1})
	neg["settle_idempotent"] = err == nil && rows == 0
	after := queryString(c, "SELECT coalesce(sum(hash_record_extended(c,2030)),0)::text FROM customer c") + "|" + queryString(c, "SELECT coalesce(sum(hash_record_extended(l,2030)),0)::text FROM ledger l")
	neg["state_unchanged"] = before == after
	for _, k := range []string{"duplicate_key_rejected", "overdraft_rejected", "missing_account_no_rows", "settle_idempotent", "state_unchanged"} {
		if !neg[k].(bool) {
			ok = false
		}
	}
	v["negative"] = neg
	v["ok"] = ok
	results.Validations[tag] = v
	writeResults()
	if !ok {
		fail("validation %s failed: %v", tag, v)
	}
}

// ---------- scenarios ----------

func referencePhases(n int64, warm bool, div int64) {
	pfx := ""
	if warm {
		pfx = "warm:"
	}
	runClosed(pfx+"profile", warm, 4, 40000/div, 0, singleOp("profile", n), false)
	runClosed(pfx+"portfolio", warm, 4, 12000/div, 0, singleOp("portfolio", n), false)
	runClosed(pfx+"report", warm, 4, 800/div, 0, singleOp("report", n), false)
	runClosed(pfx+"issue", warm, 4, 6000/div, 0, singleOp("issue", n), false)
	runClosed(pfx+"settle", warm, 4, 6000/div, 0, singleOp("settle", n), false)
	runClosed(pfx+"transfer", warm, 4, 6000/div, 0, singleOp("transfer", n), false)
	runClosed(pfx+"mixed", warm, 4, 30000/div, 0, mixedOp(n), true)
}

func warmup() {
	connect(4)
	recreateSchema()
	importCustomers(cfg.warm, true)
	referencePhases(cfg.warm, true, 10)
	// discard contents; keep process and connections
	recreateSchema()
}

func modeReference() {
	n := cfg.scale
	warmup()
	importCustomers(n, false)
	referencePhases(n, false, 1)
	validate("reference", n, 6000+3000, 6000, 3000, 12000+6000)
	connect(64)
	offset := int64(30000)
	for _, W := range []int{1, 4, 8, 16, 32, 64} {
		runClosed(fmt.Sprintf("ramp:%d", W), false, W, 30000, offset, mixedOp(n), true)
		offset += 30000
	}
	// offset is now 210000
	for _, st := range []struct {
		rate int64
		dur  float64
	}{{10000, 8}, {25000, 2}, {40000, 2}, {55000, 2}, {70000, 2}, {90000, 2}} {
		pr := runOpen(fmt.Sprintf("open:%d", st.rate), 16, st.rate, st.dur, offset, mixedOp(n), true)
		offset += pr.Ops
	}
	validate("final", n, 91000, 6000, 85000, 182000)
}

func modeConfirm() {
	n := cfg.scale
	r := cfg.rate
	warmup()
	importCustomers(n, false)
	connect(16)
	for _, op := range []string{"profile", "portfolio", "report", "issue", "settle", "transfer"} {
		runOpen("iso:"+op, 16, 10000, 1, 0, singleOp(op, n), false)
	}
	runOpen("iso:mixed", 16, 10000, 5, 0, mixedOp(n), true)
	if r > 0 {
		runOpen(fmt.Sprintf("confirm:%d", r), 16, r, 30, 50000, mixedOp(n), true)
	}
	validate("final", n, 15000+3*r, 10000, 5000+3*r, 30000+6*r)
}

func main() {
	flag.StringVar(&cfg.dsn, "dsn", "", "PostgreSQL connection string")
	flag.StringVar(&cfg.sqlDir, "sqldir", "sql", "directory with schema.sql and operations.sql")
	flag.Int64Var(&cfg.scale, "scale", 100000, "number of customers")
	flag.StringVar(&cfg.mode, "mode", "reference", "reference | confirm")
	flag.Int64Var(&cfg.rate, "rate", 0, "confirmation rate (ops/s)")
	flag.StringVar(&cfg.out, "out", "result.json", "result file")
	flag.Int64Var(&cfg.warm, "warm", 20000, "warm-up customers")
	flag.Parse()
	bi, _ := debug.ReadBuildInfo()
	drv := "pgx"
	for _, d := range bi.Deps {
		if d.Path == "github.com/jackc/pgx/v5" {
			drv = "pgx " + d.Version
		}
	}
	results.Lang = "go"
	results.Runtime = runtime.Version() + " " + runtime.GOOS + "/" + runtime.GOARCH
	results.Driver = drv
	results.Mode = cfg.mode
	results.Scale = cfg.scale
	results.Rate = cfg.rate
	results.Flags = "go build (default flags); GOMAXPROCS=" + itoa(int64(runtime.GOMAXPROCS(0))) + "; default GC"
	results.Started = time.Now().Format(time.RFC3339)
	loadSQL()
	connect(1)
	results.Server = queryString(conns[0], "SELECT version()")
	switch cfg.mode {
	case "reference":
		modeReference()
	case "confirm":
		modeConfirm()
	default:
		fail("unknown mode %s", cfg.mode)
	}
	mark("done", "", nil)
	writeResults()
}
