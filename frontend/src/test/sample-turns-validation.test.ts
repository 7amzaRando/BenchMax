import { describe, it, expect } from 'vitest'
import { sampleTurns } from '@/lib/api'

describe('sampleTurns element validation', () => {
  const good = { turn: 0, role: 'assistant', content: 'hello', tps: 12.5, ttft: 0.2, response_tokens: 10 }

  it('keeps well-formed turns unchanged without flagging a parse error', () => {
    expect(sampleTurns({ turns: [good] })).toEqual({ turns: [good], parseError: false })
    expect(sampleTurns({ turns: JSON.stringify([good]) })).toEqual({ turns: [good], parseError: false })
  })

  it('drops non-objects and wrong-typed role/content, flagging the parse', () => {
    const badRole = { turn: 1, role: 7, content: 'oops' }
    const badContent = { turn: 2, role: 'user', content: { text: 'oops' } }
    const result = sampleTurns({ turns: [good, null, 'nope', badRole, badContent] })
    expect(result.turns).toEqual([good])
    expect(result.parseError).toBe(true)
  })

  it('drops turns whose numeric timing/token fields are not finite numbers', () => {
    const stringTps = { turn: 1, role: 'assistant', content: 'x', tps: 'fast' }
    const nanTtft = { turn: 2, role: 'assistant', content: 'x', ttft: NaN }
    const badTokens = { turn: 3, role: 'assistant', content: 'x', response_tokens: '12' }
    const result = sampleTurns({ turns: [good, stringTps, nanTtft, badTokens] })
    expect(result.turns).toEqual([good])
    expect(result.parseError).toBe(true)
  })

  it('validates elements of a JSON string array the same way', () => {
    const result = sampleTurns({ turns: JSON.stringify([{ turn: 0, role: 'tool', content: 'ok' }, [1, 2]]) })
    expect(result.turns).toEqual([{ turn: 0, role: 'tool', content: 'ok' }])
    expect(result.parseError).toBe(true)
  })
})
