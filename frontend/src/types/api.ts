// Mirrors serving/app/schemas.py. Update these first when the backend contract changes.

export type InputType = "image" | "text";

export interface HealthResponse {
  status: string;
  model_name: string;
  model_version: number;
}

export interface VersionResponse {
  model_name: string;
  model_version: number;
  input_type: InputType;
  labels: string[];
  git_commit: string | null;
  pushed_at: string | null;
  test_metrics: Record<string, number> | null;
  /** Null for versions exported before evaluation/benchmarking existed. */
  evaluation: Evaluation | null;
  benchmark: Benchmark | null;
  gate: GateResult | null;
  image_tag: string | null;
}

export interface ClassStats {
  precision: number;
  recall: number;
  f1: number;
  support: number;
}

/** training/metrics.py summarize() detail block. */
export interface Evaluation {
  class_order: string[];
  per_class: Record<string, ClassStats>;
  /** confusion_matrix[true][predicted] = count, in class_order. */
  confusion_matrix: number[][];
}

export interface LatencyStats {
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
  mean_ms: number;
  throughput_per_s: number | null;
}

/** training/benchmark.py output. */
export interface Benchmark {
  device: string;
  iters: number;
  /** Keyed by batch size as a string ("1", "8", "32"). */
  batch_sizes: Record<string, LatencyStats>;
  hardware: {
    machine?: string;
    processor?: string;
    system?: string;
    cpu_count?: number | null;
    torch_version?: string;
    num_threads?: number;
  };
  peak_rss_bytes?: number | null;
  model_size_bytes?: number;
}

/** scripts/model_gate.py result, recorded by push_model.py. */
export interface GateResult {
  passed: boolean;
  baseline_version: number | null;
  failures: string[];
  warnings: string[];
  overridden?: boolean;
}

export type PredictRequest = { image_base64: string } | { text: string };

export interface PredictResponse {
  model_name: string;
  model_version: number;
  label: string;
  class_index: number;
  confidence: number;
  probabilities: Record<string, number>;
}

/** Answered by the Vercel function itself, not the model API. */
export interface ConfigResponse {
  backend: string | null;
}
