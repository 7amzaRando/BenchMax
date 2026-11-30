import type { RunDetails, RunSample } from '@/lib/api'

/**
 * Rows shaped like real `GET /api/runs/{id}` results: legacy snake_case keys,
 * display keys, think-wrapped raw responses and malformed `turns` payloads.
 * Never mock a run result with `samples: []` — the seams live in the rows.
 */
export const legacyFailureRow: RunSample = {
  ID: 1,
  task_id: 'HumanEval/3',
  Correct: false,
  tps: 0,
  ttft: 0,
  elapsed_time: 12.4,
  error_message: 'Repetition detected — model output is looping (sample skipped)',
  category: 'Coding',
  raw_response: '<think>trying again and again</think>',
}

export const thinkWrappedRow: RunSample = {
  ID: 2,
  Task: 'AIME/7',
  Correct: '✅',
  TPS: 41.3,
  'TTFT (s)': 0.31,
  Elapsed: 4.2,
  Error: '',
  Category: 'Math',
  // The think text differs from the graded answer — scorers must never see it.
  raw_response: '<think>I should multiply 6 by 7. The answer is probably 12.</think>\nFINAL_ANSWER = 42',
  turns: [
    { turn: 0, role: 'user', content: 'Compute 6 * 7.' },
    { turn: 1, role: 'assistant', content: 'FINAL_ANSWER = 42', tps: 41.3, ttft: 0.31, response_tokens: 9 },
  ],
}

export const noAnswerRow: RunSample = {
  ID: 3,
  task_id: 'ARC-Challenge/11',
  Correct: false,
  tps: 8.0,
  ttft: 0.5,
  elapsed_time: 30.0,
  error_message: 'NO_ANSWER_ERROR',
  category: 'Knowledge',
  // Nothing after </think> — an empty answer is a first-class failure, not a pass.
  raw_response: '<think>reasoning that never terminates and emits no answer</think>',
}

export const malformedTurnsRow: RunSample = {
  ID: 4,
  Task: 'ZebraLogic/2',
  Correct: false,
  TPS: 0,
  'TTFT (s)': 0,
  Elapsed: 2.0,
  Error: 'Conversation data corrupt',
  category: 'Logic',
  raw_response: 'answer that never arrived',
  turns: '[{"turn":1,"role":7,"content":"oops"},null]',
}

export const productionSamples: RunSample[] = [
  legacyFailureRow,
  thinkWrappedRow,
  noAnswerRow,
  malformedTurnsRow,
]

export function productionRunDetails(overrides: Partial<RunDetails> = {}): RunDetails {
  return {
    summary: '4 samples · 1 correct',
    benchmark_name: 'Reasoning mix',
    samples: productionSamples,
    samples_total: 4,
    sample_limit: 200,
    failed_tasks: ['HumanEval/3', 'ARC-Challenge/11', 'ZebraLogic/2'],
    selected_failed: null,
    failure_breakdown: { repetition: 1, wrong_answer: 1, no_answer: 1, skipped: 0 },
    failure_total: 3,
    token_chart: [],
    ttft_histogram: [],
    tps_histogram: [],
    category_chart: [],
    ...overrides,
  }
}

/** A run whose first page is capped at 200 of 237 samples — exercises the
 *  `sample_limit` / "Load all samples" path without fabricating 237 rows by hand. */
export function largeRunDetails(): RunDetails {
  const samples: RunSample[] = Array.from({ length: 200 }, (_, i) => ({
    ID: i + 1,
    task_id: `LiveBench/${i}`,
    Correct: i % 3 === 0 ? '✅' : '❌',
    TPS: 10 + i / 10,
    'TTFT (s)': 0.2,
    Elapsed: 1.5,
    Error: '',
    category: 'Batch',
  }))
  return {
    summary: 'Showing first 200 of 237 samples',
    benchmark_name: 'LiveBench',
    samples,
    samples_total: 237,
    sample_limit: 200,
    failed_tasks: ['LiveBench/1'],
    selected_failed: null,
    token_chart: [],
    ttft_histogram: [],
    tps_histogram: [],
    category_chart: [],
  }
}

/** Diff HTML from a run whose model output contained markup. The UI must run
 *  this through DOMPurify before `dangerouslySetInnerHTML`. */
export const maliciousDiffHtml =
  '<div class="diff"><p>safe diff text</p>' +
  '<script>window.__pwned = true</script>' +
  '<img src=x onerror="window.__pwned=true">' +
  '<a href="javascript:alert(1)">click</a></div>'
