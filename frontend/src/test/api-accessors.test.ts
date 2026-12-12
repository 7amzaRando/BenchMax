import { describe, it, expect } from 'vitest'
import {
  modelContextLength,
  modelQuantization,
  normalizeQuantization,
  sampleCategory,
  sampleElapsed,
  sampleError,
  sampleTask,
  sampleTps,
  sampleTtft,
  sampleTurns,
  type RunSample,
} from '@/lib/api'

describe('shared API accessors', () => {
  it('reads both display-key and legacy-key sample shapes', () => {
    const modern: RunSample = {
      Task: 'HumanEval/0', Correct: '✅', 'TTFT (s)': 0.25, TPS: 42.5,
      Elapsed: 3.2, Error: 'boom', category: 'easy',
    }
    const legacy: RunSample = {
      task_id: 'AIME/12', ttft: 0.8, tps: 11, elapsed_time: 9, error_message: 'timeout', Category: 'hard',
    }
    expect(sampleTask(modern)).toBe('HumanEval/0')
    expect(sampleTask(legacy)).toBe('AIME/12')
    expect(sampleTtft(modern)).toBe(0.25)
    expect(sampleTtft(legacy)).toBe(0.8)
    expect(sampleTps(modern)).toBe(42.5)
    expect(sampleTps(legacy)).toBe(11)
    expect(sampleElapsed(modern)).toBe(3.2)
    expect(sampleElapsed(legacy)).toBe(9)
    expect(sampleError(modern)).toBe('boom')
    expect(sampleError(legacy)).toBe('timeout')
    expect(sampleCategory(modern)).toBe('easy')
    expect(sampleCategory(legacy)).toBe('hard')
  })

  it('keeps a real zero instead of falling through to the placeholder', () => {
    expect(sampleTtft({ 'TTFT (s)': 0, ttft: 9 })).toBe(0)
    expect(sampleTps({ TPS: 0, tps: 9 })).toBe(0)
    expect(sampleTask({})).toBe('')
    expect(sampleError({})).toBe('')
  })

  it('parses stored turns without throwing on malformed data', () => {
    const turn = { turn: 0, role: 'assistant', content: 'hi' }
    expect(sampleTurns({ turns: [turn] })).toEqual({ turns: [turn], parseError: false })
    expect(sampleTurns({ turns: JSON.stringify([turn]) })).toEqual({ turns: [turn], parseError: false })
    expect(sampleTurns({ turns: '{not json' })).toEqual({ turns: [], parseError: true })
    expect(sampleTurns({ turns: '{"not":"an array"}' })).toEqual({ turns: [], parseError: true })
    expect(sampleTurns({})).toEqual({ turns: [], parseError: false })
  })

  it('reads context length from every provider metadata key', () => {
    expect(modelContextLength({ context_length: 65536 })).toBe(65536)
    expect(modelContextLength({ max_context_length: '8192' })).toBe('8192')
    expect(modelContextLength({ context_window: 4096 })).toBe(4096)
    expect(modelContextLength({})).toBeNull()
    expect(modelContextLength(null)).toBeNull()
  })

  it('prefers the loaded context over the model maximum', () => {
    expect(modelContextLength({ loaded_context_length: 65536, max_context_length: 262144 })).toBe(65536)
    expect(modelContextLength({ loaded_context_length: 0, max_context_length: 262144 })).toBe(0)
  })

  it('normalizes v0 string and v1 object quantization', () => {
    expect(normalizeQuantization('Q5_K_M')).toBe('Q5_K_M')
    expect(normalizeQuantization({ name: 'Q5_K_S', bits_per_weight: 5 })).toBe('Q5_K_S')
    expect(normalizeQuantization({})).toBeNull()
    expect(normalizeQuantization('  ')).toBeNull()
    expect(modelQuantization({ quantization: 'Q4_K_M' })).toBe('Q4_K_M')
    expect(modelQuantization({ quantization: { name: 'Q5_K_M' } })).toBe('Q5_K_M')
    expect(modelQuantization({ quant: 'Q6_K' })).toBe('Q6_K')
    expect(modelQuantization({ quantization: { name: '' }, quant: 'Q8_0' })).toBe('Q8_0')
    expect(modelQuantization({})).toBeNull()
    expect(modelQuantization(null)).toBeNull()
  })
})
