// Model page sections for the per-version test/benchmark data in metrics.json:
// per-class accuracy, confusion matrix, CPU latency benchmark and the push regression
// gate. Every section copes with a null block - versions exported before
// evaluation/benchmarking existed simply show a "not measured" note.

import { AlertTriangle, CheckCircle2, Gauge, Grid3x3, ListChecks, ShieldCheck, XCircle } from "lucide-react";
import type { ReactNode } from "react";
import type { Benchmark, Evaluation, GateResult } from "../types/api";
import { pct, titleCase } from "../lib/format";
import { Badge, Card, cx, Eyebrow, IconCircle, SectionTitle } from "./ui";

const EXPORT_HINT = "python -m training.export --model <name>, then push_model.py";

function NotMeasured({ icon, what }: { icon: ReactNode; what: string }) {
  return (
    <div className="flex items-start gap-4 rounded-3xl border border-dashed border-line-strong p-4">
      <IconCircle size="sm" className="!size-10">
        {icon}
      </IconCircle>
      <div className="min-w-0 text-sm">
        <p>No {what} for this version</p>
        <p className="mt-0.5 text-muted">
          It was exported before this was recorded. Re-export and push to see it:{" "}
          <code className="break-words text-xs">{EXPORT_HINT}</code>
        </p>
      </div>
    </div>
  );
}

/** Thin bar like ProbabilityBars, for 0..1 values. */
function Bar({ value, emphasis }: { value: number; emphasis?: boolean }) {
  return (
    <span className="block h-[3px] overflow-hidden rounded-full bg-line" aria-hidden>
      <span
        className={cx("block h-full rounded-full", emphasis ? "bg-rose-500" : "bg-primary")}
        style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }}
      />
    </span>
  );
}

// ---------------------------------------------------------------- per-class

export function ClassBreakdownCard({ evaluation, className }: { evaluation: Evaluation | null; className?: string }) {
  return (
    <Card className={cx("min-w-0", className)}>
      <SectionTitle hint="Precision, recall and F1 per class on the held-out test set">
        Per-class accuracy
      </SectionTitle>
      {!evaluation || evaluation.class_order.length === 0 ? (
        <NotMeasured icon={<ListChecks className="size-4" aria-hidden />} what="per-class results" />
      ) : (
        <ClassTable evaluation={evaluation} />
      )}
    </Card>
  );
}

function ClassTable({ evaluation }: { evaluation: Evaluation }) {
  const rows = evaluation.class_order
    .map((name) => ({ name, ...evaluation.per_class[name] }))
    .filter((r) => r.f1 !== undefined);
  const weakest = rows.reduce((a, b) => (b.f1 < a.f1 ? b : a), rows[0]);
  const strongest = rows.reduce((a, b) => (b.f1 > a.f1 ? b : a), rows[0]);

  return (
    <div className="relative -mx-2 overflow-x-auto px-2">
      <table className="w-full min-w-[420px] text-sm">
        <caption className="sr-only">Per-class precision, recall, F1 and support</caption>
        <thead>
          <tr className="text-left text-[11px] uppercase tracking-[0.08em] text-muted">
            <th scope="col" className="pb-3 font-medium">Class</th>
            <th scope="col" className="pb-3 text-right font-medium">Precision</th>
            <th scope="col" className="w-[28%] pb-3 pl-4 font-medium">Recall</th>
            <th scope="col" className="pb-3 text-right font-medium">F1</th>
            <th scope="col" className="pb-3 text-right font-medium">Samples</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((r) => {
            const isWeakest = rows.length > 1 && r.name === weakest.name;
            return (
              <tr key={r.name}>
                <th scope="row" className="py-2.5 pr-3 text-left font-normal">
                  <span className="inline-flex flex-wrap items-center gap-2">
                    {titleCase(r.name)}
                    {isWeakest && <Badge tone="dashed">Weakest</Badge>}
                    {rows.length > 1 && r.name === strongest.name && <Badge tone="outline">Best</Badge>}
                  </span>
                </th>
                <td className="py-2.5 text-right tabular-nums">{pct(r.precision)}</td>
                <td className="py-2.5 pl-4">
                  <div className="flex items-center gap-2">
                    <span className="w-12 shrink-0 tabular-nums">{pct(r.recall)}</span>
                    <span className="flex-1">
                      <Bar value={r.recall} emphasis={isWeakest} />
                    </span>
                  </div>
                </td>
                <td className={cx("py-2.5 text-right tabular-nums", isWeakest && "font-semibold")}>
                  {pct(r.f1)}
                </td>
                <td className="py-2.5 text-right tabular-nums text-muted">{r.support.toLocaleString()}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------- confusion matrix

export function ConfusionMatrixCard({ evaluation, className }: { evaluation: Evaluation | null; className?: string }) {
  const ok = evaluation && evaluation.confusion_matrix.length > 0;
  return (
    <Card className={cx("min-w-0", className)}>
      <SectionTitle hint="Rows are the true class, columns what the model predicted. Shade = share of the row.">
        Confusion matrix
      </SectionTitle>
      {ok ? (
        <Matrix evaluation={evaluation} />
      ) : (
        <NotMeasured icon={<Grid3x3 className="size-4" aria-hidden />} what="confusion matrix" />
      )}
    </Card>
  );
}

function Matrix({ evaluation }: { evaluation: Evaluation }) {
  const names = evaluation.class_order;
  const cm = evaluation.confusion_matrix;
  const rowTotals = cm.map((row) => row.reduce((a, b) => a + b, 0));

  // The single most common mistake (largest off-diagonal share of its row).
  let worst: { t: number; p: number; share: number } | null = null;
  cm.forEach((row, t) =>
    row.forEach((v, p) => {
      const share = rowTotals[t] ? v / rowTotals[t] : 0;
      if (t !== p && v > 0 && (!worst || share > worst.share)) worst = { t, p, share };
    }),
  );
  const top = worst as { t: number; p: number; share: number } | null;

  const cols = `minmax(5.5rem, auto) repeat(${names.length}, minmax(2.25rem, 1fr))`;

  return (
    <div>
      {top && (
        <p className="mb-4 text-sm">
          <span className="text-muted">Most common mistake: </span>
          {titleCase(names[top.t])} → {titleCase(names[top.p])}{" "}
          <span className="tabular-nums text-muted">({pct(top.share)} of {titleCase(names[top.t])})</span>
        </p>
      )}
      <div className="relative -mx-2 overflow-x-auto px-2 pb-1">
        <div
          role="table"
          aria-label="Confusion matrix: rows true class, columns predicted class"
          className="grid min-w-max gap-[3px] text-[11px]"
          style={{ gridTemplateColumns: cols }}
        >
          <div role="row" className="contents">
            <span role="columnheader" className="self-end pb-1 text-[10px] uppercase tracking-[0.08em] text-muted">
              True ↓ / Pred →
            </span>
            {names.map((n, i) => (
              <span
                key={n}
                role="columnheader"
                title={titleCase(n)}
                className="truncate pb-1 text-center uppercase tracking-[0.04em] text-muted"
              >
                {names.length > 6 ? titleCase(n).slice(0, 3) : titleCase(n)}
                <span className="sr-only">{` (${i})`}</span>
              </span>
            ))}
          </div>
          {cm.map((row, t) => (
            <div role="row" key={names[t]} className="contents">
              <span role="rowheader" className="flex items-center truncate pr-2 text-xs">
                {titleCase(names[t])}
              </span>
              {row.map((v, p) => {
                const share = rowTotals[t] ? v / rowTotals[t] : 0;
                const diag = t === p;
                const label = `True ${titleCase(names[t])}, predicted ${titleCase(names[p])}: ${v.toLocaleString()} (${pct(share)})`;
                return (
                  <span
                    key={p}
                    role="cell"
                    title={label}
                    aria-label={label}
                    className={cx(
                      "grid aspect-square min-h-9 place-items-center rounded-md tabular-nums",
                      share > 0.5 ? "text-on-primary" : diag ? "text-ink" : share > 0.05 ? "text-ink" : "text-muted",
                      !diag && share > 0.1 && "ring-1 ring-rose-500/70",
                    )}
                    style={{
                      backgroundColor:
                        share > 0
                          ? `color-mix(in srgb, var(--primary) ${Math.round(8 + share * 92)}%, transparent)`
                          : "var(--subtle)",
                    }}
                  >
                    {v >= 1000 ? `${(v / 1000).toFixed(1)}k` : v}
                  </span>
                );
              })}
            </div>
          ))}
        </div>
      </div>
      <p className="mt-3 text-xs text-muted">
        The strongest shades should sit on the diagonal (correct answers). Outlined cells are mistakes taking more than 10% of their row.
      </p>
    </div>
  );
}

// ---------------------------------------------------------------- latency benchmark

const fmtBytes = (b?: number | null) =>
  b == null ? "n/a" : b >= 2 ** 20 ? `${(b / 2 ** 20).toFixed(1)} MB` : `${(b / 1024).toFixed(1)} KB`;
const fmtMs = (ms: number) => (ms < 10 ? ms.toFixed(2) : ms < 100 ? ms.toFixed(1) : Math.round(ms).toString());

export function LatencyCard({ benchmark, className }: { benchmark: Benchmark | null; className?: string }) {
  return (
    <Card tone="contrast" className={cx("min-w-0", className)}>
      <SectionTitle onContrast hint="CPU inference time of model.pt, measured at export">
        Latency benchmark
      </SectionTitle>
      {!benchmark ? (
        <div className="rounded-3xl p-4 text-sm ring-1 ring-contrast-line">
          <p>No benchmark for this version</p>
          <p className="mt-0.5 text-contrast-muted">
            Re-export and push to measure it: <code className="break-words text-xs">{EXPORT_HINT}</code>
          </p>
        </div>
      ) : (
        <LatencyBody benchmark={benchmark} />
      )}
    </Card>
  );
}

function LatencyBody({ benchmark }: { benchmark: Benchmark }) {
  const sizes = Object.entries(benchmark.batch_sizes).sort((a, b) => Number(a[0]) - Number(b[0]));
  const single = benchmark.batch_sizes["1"];
  const hw = benchmark.hardware;
  const maxP99 = Math.max(...sizes.map(([, s]) => s.p99_ms), 1e-9);

  return (
    <div>
      {single && (
        <>
          <Eyebrow onContrast>Single input, p95</Eyebrow>
          <p className="mt-1 text-6xl font-light tracking-tight tabular-nums">
            {fmtMs(single.p95_ms)}
            <span className="ml-1 text-2xl text-contrast-muted">ms</span>
          </p>
          <p className="mt-1 text-xs text-contrast-muted">
            p50 {fmtMs(single.p50_ms)} ms · p99 {fmtMs(single.p99_ms)} ms
          </p>
        </>
      )}

      <div className="relative -mx-2 mt-7 overflow-x-auto px-2">
        <table className="w-full min-w-[380px] text-sm">
          <caption className="sr-only">Latency per batch size</caption>
          <thead>
            <tr className="text-left text-[11px] uppercase tracking-[0.08em] text-contrast-muted">
              <th scope="col" className="pb-3 font-medium">Batch</th>
              <th scope="col" className="pb-3 text-right font-medium">p50</th>
              <th scope="col" className="pb-3 text-right font-medium">p95</th>
              <th scope="col" className="pb-3 text-right font-medium">p99</th>
              <th scope="col" className="pb-3 text-right font-medium">Items/s</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-contrast-line">
            {sizes.map(([bs, s]) => (
              <tr key={bs}>
                <th scope="row" className="py-2.5 text-left font-normal">
                  <span className="tabular-nums">{bs}</span>
                  <span className="mt-1.5 block h-[3px] w-20 overflow-hidden rounded-full bg-white/15" aria-hidden>
                    <span className="block h-full rounded-full bg-on-contrast" style={{ width: `${(s.p99_ms / maxP99) * 100}%` }} />
                  </span>
                </th>
                <td className="py-2.5 text-right tabular-nums">{fmtMs(s.p50_ms)} ms</td>
                <td className="py-2.5 text-right tabular-nums">{fmtMs(s.p95_ms)} ms</td>
                <td className="py-2.5 text-right tabular-nums">{fmtMs(s.p99_ms)} ms</td>
                <td className="py-2.5 text-right tabular-nums">
                  {s.throughput_per_s != null ? Math.round(s.throughput_per_s).toLocaleString() : "n/a"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <dl className="mt-6 grid grid-cols-2 gap-x-6 gap-y-3 text-sm sm:grid-cols-3">
        <Stat label="Model size" value={fmtBytes(benchmark.model_size_bytes)} />
        <Stat label="Peak memory" value={fmtBytes(benchmark.peak_rss_bytes)} />
        <Stat label="CPU threads" value={hw.num_threads != null ? String(hw.num_threads) : "n/a"} />
        <Stat label="Machine" value={[hw.system, hw.machine].filter(Boolean).join(" · ") || "n/a"} />
        <Stat label="Torch" value={hw.torch_version ?? "n/a"} />
        <Stat label="Runs" value={`${benchmark.iters} per batch`} />
      </dl>
      <p className="mt-5 text-xs text-contrast-muted">
        Measured on the machine that exported the model, not the server. Live request latency
        on the VM also includes the network and image decoding.
      </p>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] uppercase tracking-[0.08em] text-contrast-muted">{label}</dt>
      <dd className="truncate tabular-nums" title={value}>
        {value}
      </dd>
    </div>
  );
}

// ---------------------------------------------------------------- regression gate

export function GateCard({
  gate,
  version,
  className,
}: {
  gate: GateResult | null;
  version: number;
  className?: string;
}) {
  return (
    <Card className={cx("min-w-0", className)}>
      <SectionTitle hint="Checked before this version was pushed">Release check</SectionTitle>
      {!gate ? (
        <div className="flex items-start gap-4 rounded-3xl border border-dashed border-line-strong p-4">
          <IconCircle size="sm" className="!size-10">
            <ShieldCheck className="size-4" aria-hidden />
          </IconCircle>
          <p className="text-sm text-muted">
            No regression check was recorded for v{version}. It was the first version pushed, was pushed
            with <code className="text-xs">--skip-gate</code>, or predates the gate.
          </p>
        </div>
      ) : (
        <GateBody gate={gate} version={version} />
      )}
    </Card>
  );
}

function GateBody({ gate, version }: { gate: GateResult; version: number }) {
  const status = gate.passed ? "passed" : gate.overridden ? "overridden" : "failed";
  const copy = {
    passed: { icon: <CheckCircle2 className="size-5" aria-hidden />, title: "Passed", tone: "text-emerald-600 dark:text-emerald-400" },
    overridden: { icon: <AlertTriangle className="size-5" aria-hidden />, title: "Failed, pushed with --force", tone: "text-amber-600 dark:text-amber-400" },
    failed: { icon: <XCircle className="size-5" aria-hidden />, title: "Failed", tone: "text-rose-600 dark:text-rose-400" },
  }[status];

  return (
    <div>
      <div className="flex items-center gap-3">
        <span className={copy.tone}>{copy.icon}</span>
        <div>
          <p className="text-2xl font-light tracking-tight">{copy.title}</p>
          <p className="text-xs text-muted">
            v{version} compared with {gate.baseline_version != null ? `v${gate.baseline_version}` : "the previous version"}:
            accuracy, macro F1, per-class recall, latency and model size
          </p>
        </div>
      </div>

      {gate.failures.length > 0 && (
        <div className="mt-5">
          <Eyebrow>Failed checks</Eyebrow>
          <ul className="mt-2 space-y-1.5 text-sm">
            {gate.failures.map((f) => (
              <li key={f} className="flex gap-2">
                <XCircle className="mt-0.5 size-4 shrink-0 text-rose-500" aria-hidden />
                <span className="min-w-0 break-words">{f}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {gate.warnings.length > 0 && (
        <div className="mt-5">
          <Eyebrow>Notes</Eyebrow>
          <ul className="mt-2 space-y-1.5 text-sm text-muted">
            {gate.warnings.map((w) => (
              <li key={w} className="flex gap-2">
                <Gauge className="mt-0.5 size-4 shrink-0" aria-hidden />
                <span className="min-w-0 break-words">{w}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
