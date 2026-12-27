// The turn ledger: what each turn and step cost and added.
import { expect } from 'claude-code/testing'
import { addedTokens, completeTurn, CONTINUATION, finishStep, fitLine, formatLedger, promptLabel, startStep, startTurn, STEP_HEAD, stepLine, totalLine, TURN_CAP, turnTitle, turnUsage } from './ledger'
import { stand, test } from './lab.kit'

type Any = any
const fmt = (n: number) => String(n)
const usage = (a: number, b: number, c: number, d: number) => ({ input_tokens: a, cache_creation_input_tokens: b, cache_read_input_tokens: c, output_tokens: d })
const sample = () => {
  let turns = startTurn([], { turnId: 't', at: 0, prompt: 'fix it' })
  turns = startStep(turns, 't', { index: 0, at: 1_000, tallyChars: 400, uuid: 'u1' })
  turns = finishStep(turns, 't', 0, { at: 3_500, usage: usage(7, 80, 900, 12), tools: ['Read', 'Bash'] })
  turns = startStep(turns, 't', { index: 1, at: 4_000, tallyChars: 4_400, uuid: 'u2' })
  return turns
}

test('steps record usage, tools, time and anchors; the last one waits for its end', () => {
  const [turn] = sample() as Any
  expect(turn.steps[0]).toEqual({ index: 0, startedAt: 1_000, endedAt: 3_500, usage: { uncached: 7, cacheWrite: 80, cacheRead: 900, output: 12 }, tools: ['Read', 'Bash'], tallyAtStart: 400, startUuid: 'u1' })
  expect(turn.steps[1]).toMatchObject({ usage: null, tools: [], startUuid: 'u2' })
  expect(addedTokens(turn, 0)).toBe(1_000)
  expect(addedTokens(turn, 1)).toBeUndefined()
  const [done] = completeTurn([turn], 't', { durationMs: 9_000, reason: 'answer', tallyChars: 4_800, uuid: 'u3' }) as Any
  expect(done).toMatchObject({ durationMs: 9_000, reason: 'answer', tallyAtEnd: 4_800, endUuid: 'u3' })
  expect(addedTokens(done, 1)).toBe(100)
  expect(addedTokens(done, 5)).toBeUndefined()
  expect(turnUsage(done)).toEqual({ uncached: 7, cacheWrite: 80, cacheRead: 900, output: 12 })
})

test('a turn never seen to start is not invented', () => {
  expect(startStep([], 'x', { index: 0, at: 0, tallyChars: 0 })).toEqual([])
  expect(completeTurn(sample(), 'x', { durationMs: 1, reason: 'answer', tallyChars: 0 })).toEqual(sample())
})

test('the ledger keeps the last twenty turns', () => {
  let turns: Any[] = []
  for (let index = 0; index < 25; index += 1) turns = startTurn(turns, { turnId: `t${index}`, at: 0, prompt: '' })
  expect(TURN_CAP).toBe(20)
  expect([turns.length, turns[0].turnId, turns.at(-1).turnId]).toEqual([20, 't5', 't24'])
})

test('a turn is labelled by its prompt, commands as typed, markup dropped', () => {
  expect(promptLabel('<command-message>x</command-message>\n<command-name>/review</command-name>\n<command-args>1</command-args>')).toBe('/review')
  expect(promptLabel('<command-name>review</command-name>')).toBe('/review')
  expect(promptLabel('  one <b>two</b>\n\n three ')).toBe('one two three')
  expect(promptLabel('x'.repeat(200))).toBe('x'.repeat(60))
})

test('its lines read as documented and line up with their heads', () => {
  const [turn] = sample() as Any
  expect(turnTitle(turn)).toBe('▸ running · … · fix it')
  expect(turnTitle({ ...turn, durationMs: 12_440, reason: 'answer', prompt: '' }, '▾')).toBe(`▾ 12.4s · answer · ${CONTINUATION}`)
  expect(turnTitle(turn, '▸', 10)).toBe('▸ running…')
  expect(STEP_HEAD.trim().split(/\s+/)).toEqual(['step', 'uncached', 'write', 'read', 'out', 'added', 'time', 'tools'])
  const line = stepLine(turn, 0, fmt)
  expect(line.trim().split(/\s+/)).toEqual(['0', '7', '80', '900', '12', '+1000', '2.5s', 'Read,', 'Bash'])
  for (const [head, value] of [['uncached', '7'], ['write', '80'], ['read', '900'], ['out', '12'], ['added', '+1000'], ['time', '2.5s']] as const) {
    expect(line.indexOf(` ${value} `) + 1 + value.length).toBe(STEP_HEAD.indexOf(` ${head} `) + 1 + head.length) // right edges meet
  }
  expect(line.indexOf('Read')).toBe(STEP_HEAD.indexOf('tools'))
  expect(stepLine(turn, 1, fmt).trim().split(/\s+/)).toEqual(['1', '—', '—', '—', '—', '—', '—'])
  expect(stepLine(turn, 0, fmt, 20)).toHaveLength(20)
  expect(stepLine(turn, 0, fmt, Infinity, '▸ ').startsWith('▸ 0 ')).toBe(true)
  expect(totalLine(turn, fmt).trim().split(/\s+/)).toEqual(['total', '7', '80', '900', '12'])
})

test('a line is cut with an ellipsis only when too long', () => {
  expect(fitLine('abcdef', 6)).toBe('abcdef')
  expect(fitLine('abcdefg', 6)).toBe('abcde…')
  expect(fitLine('abc')).toBe('abc')
})

test('the text form lists the newest five turns first', () => {
  const turns = Array.from({ length: 7 }, (_, index) => ({ turnId: `t${index}`, startedAt: 0, prompt: `p${index}`, steps: [], durationMs: 1_000, reason: 'answer' })) as Any[]
  const text = formatLedger(turns, fmt)
  expect(text.filter(line => line.startsWith('▸')).map(line => line.split(' ').at(-1))).toEqual(['p6', 'p5', 'p4', 'p3', 'p2'])
  expect(text.slice(0, 4)).toEqual(['▸ 1.0s · answer · p6', STEP_HEAD, totalLine(turns[6], fmt), ''])
})

// --- Through the hooks ---
test('/xray-mod-turns shows each step\'s own usage, tools and growth', async ($, on) => {
  const lab = stand($, on, { stepAnswer: { toolUses: [{ name: 'Read', input: {} }], usage: { ...usage(7, 800, 40_000, 90), model: 'm' } } })
  expect(await lab.run('xray-mod-turns')).toContain('No turns recorded yet')
  await lab.start('t1', 'read the plan')
  await lab.prompt('p'.repeat(4_000)) // before the first request: no step's growth
  await lab.step('t1', 0)
  await lab.call('a', 'Read', {}, 'r'.repeat(7_998))
  await lab.call('sub', 'Bash', {}, 'z'.repeat(80_000), 'agent-1') // a subagent's window is its own
  await lab.step('t1', 1)
  await lab.say('w'.repeat(400))
  await lab.complete('t1', 2_500)
  const lines = (await lab.run('xray-mod-turns')).split('\n').map(line => line.trim().replace(/\s+/g, ' '))
  expect(lines[0]).toBe('▸ 2.5s · answer · read the plan')
  expect(lines[2]).toBe('0 7 800 40.0k 90 +2.0k 1.0s Read')
  expect(lines[3]).toMatch(/^1 7 800 40\.0k 90 \+100 \d\.0s Read$/) // a count between the steps reads the stand-in clock too
  expect(lines[4]).toBe('total 14 1.6k 80.0k 180')
})

test('subagent turns are not recorded, and failed ones keep their reason', async ($, on) => {
  const lab = stand($, on)
  await lab.start('sub', 'inner', { agentId: 'agent-1' })
  await lab.complete('sub', 5, { agentId: 'agent-1' })
  await lab.start('t1', 'stop me')
  await lab.complete('t1', 1_000, { reason: 'aborted', isAborted: true })
  const text = await lab.run('xray-mod-turns')
  expect(text).not.toContain('inner')
  expect(text).toContain('1.0s · aborted · stop me')
})

test('a step across a compaction still adds what it added, never less than nothing', async ($, on) => {
  const lab = stand($, on)
  await lab.call('old', 'Bash', {}, 'x'.repeat(400_000))
  await lab.start('t1')
  await lab.step('t1', 0)
  await lab.compact({ trigger: 'auto' })
  await lab.call('n', 'Read', {}, 'y'.repeat(3_998))
  await lab.step('t1', 1)
  await lab.complete('t1')
  const text = await lab.run('xray-mod-turns')
  expect(text).toContain('+1.0k')
  expect(text).not.toContain('+-')
})

test('the plugin never swallows a model request or its result', async ($, on) => {
  const lab = stand($, on, { stepAnswer: { answer: 'the reply' } })
  await lab.start('t1')
  expect((await lab.step('t1', 0)).answer).toBe('the reply')
  expect((await lab.step('t9', 0, { agentId: 'agent-1' })).answer).toBe('the reply')
})
