// What counts, and on whose account: the tally, its table and its text form.
import { expect } from 'claude-code/testing'
import { classify, describe, EMPTY_LEDGER, mcpServerOf, sourceFor, toRow } from './attribution'
import { buildTable, conversationLabel, mcpServerNames, rebaseTally, reconcile } from './contributions'
import { breakdown, stand, test, used } from './lab.kit'

type Any = any
const row = (door: string, content: Any[], more: Any = {}): Any =>
  toRow({ door, origin: more.origin ?? { kind: 'engine' }, agentId: more.agentId, message: { type: 'user', content, name: more.name, isMeta: more.isMeta } } as Any)
const use = (id: string, name: string, input: Any = {}) => row('response', [{ type: 'tool_use', id, name, input }])
const result = (id: string, content: Any) => row('tool-result', [{ type: 'tool_result', tool_use_id: id, content }])
const feed = (rows: Any[]) => rows.reduce((state, one) => {
  const out = classify(one, state.ledger)
  return { ledger: out.ledger, all: [...state.all, ...out.contributions] }
}, { ledger: EMPTY_LEDGER, all: [] as Any[] })
const tally = (source: string, item: string, chars: number, calls = 1, isInferred = false): Any => ({ source, item, chars, calls, isInferred })
const nodeOf = (table: Any, key: string) => table.nodes.find((one: Any) => one.key === key)

test('each kind of call is filed under its own category', () => {
  expect(sourceFor('Skill', { skill: 'commit' })).toEqual({ source: 'skill', item: 'commit' })
  expect(sourceFor('Agent', { subagent_type: 'reviewer' })).toEqual({ source: 'agent', item: 'reviewer' })
  expect(sourceFor('Agent', {})).toEqual({ source: 'agent', item: 'general-purpose' })
  expect(sourceFor('mcp__my_server__find_it', {})).toEqual({ source: 'mcp', item: 'my_server' })
  expect(sourceFor('Bash', {})).toEqual({ source: 'tool', item: 'Bash' })
  expect(mcpServerOf('mcp__a__b__c')).toBe('a')
  expect(mcpServerOf('Read')).toBeUndefined()
})

test('a call is named by what it touched', () => {
  expect(describe('Read', { file_path: 'C:\\a b\\notes.md' })).toBe('Read(notes.md)')
  expect(describe('Read', { file_path: '/home/me/x.ts' })).toBe('Read(x.ts)')
  expect(describe('Agent', { subagent_type: 'reviewer' })).toBe('Agent(reviewer)')
  expect(describe('ToolSearch', { query: 'select:X' })).toBe('ToolSearch(select:X)')
  expect(describe('Skill', {})).toBe('Skill')
})

test('text, thinking, call input and results are measured; pictures are not', () => {
  const flat = row('response', [{ type: 'text', text: 'abcd' }, { type: 'thinking', thinking: 'xyz' }, { type: 'image' },
    { type: 'tool_use', id: 'a', name: 'Bash', input: { a: 1 } }, { type: 'tool_result', tool_use_id: 'a', content: [{ type: 'text', text: '12' }, { type: 'image' }, { type: 'text', text: '345' }] }])
  expect(flat.blocks.map((one: Any) => one.chars)).toEqual([4, 3, 7, 5])
})

test('a result lands on the call that asked for it, in any order', () => {
  const { all } = feed([use('a', 'Read'), use('b', 'Bash'), result('b', 'bb'), result('a', 'aaaaa'), result('zz', '?')])
  expect(all.map(one => [one.item, one.chars])).toEqual([['Read', 2], ['Bash', 2], ['Bash', 2], ['Read', 5], ['unknown', 1]])
})

test('a skill body joins its skill, marked as inferred; another tool\'s text does not', () => {
  const start = [use('s', 'Skill', { skill: 'commit' }), result('s', 'Launching')]
  const text = [{ type: 'text', text: 'b'.repeat(50) }]
  const own = feed([...start, row('tool-message', text, { origin: { kind: 'tool', tool: 'Skill' }, isMeta: true })]).all.at(-1)
  expect(own).toMatchObject({ source: 'skill', item: 'commit', chars: 50, isInferred: true, callId: 's' })
  const other = feed([...start, row('tool-message', text, { origin: { kind: 'tool', tool: 'Read' } })]).all.at(-1)
  expect(other).toMatchObject({ source: 'other', item: 'tool-message' })
  expect(other.isInferred).toBeUndefined()
})

test('text is filed by the door it came in by', () => {
  const text = [{ type: 'text', text: 'hello' }]
  const of = (door: string, more: Any = {}) => { const { source, item } = feed([row(door, text, more)]).all[0]; return `${source}/${item}` }
  expect(of('prompt')).toBe('prompt/prompt')
  expect(of('response')).toBe('assistant/text')
  expect(of('hook-context')).toBe('hook/hook-context')
  expect(of('attachment', { name: 'skill_listing' })).toBe('injection/skill_listing')
  expect(of('attachment')).toBe('injection/attachment')
  expect(of('notice')).toBe('other/notice')
  expect(feed([row('prompt', [{ type: 'image' }])]).all).toEqual([])
})

test('the call ledger forgets answered calls, keeps waiting ones and the last answered', () => {
  const many = Array.from({ length: 200 }, (_, index) => [use(`c${index}`, 'Bash'), result(`c${index}`, 'x')]).flat()
  const { ledger } = feed([use('waiting', 'Read'), ...many])
  expect(Object.keys(ledger.calls).sort()).toEqual(['c199', 'waiting'])
  expect(ledger.lastResultId).toBe('c199')
  const late = classify(result('waiting', 'four'), ledger)
  expect(late.contributions[0]).toMatchObject({ item: 'Read', chars: 4 })
  // two results in one row: only the later one can still be followed by a body
  const both = feed([use('a', 'Read'), use('b', 'Bash'), row('tool-result', [{ type: 'tool_result', tool_use_id: 'a', content: 'x' }, { type: 'tool_result', tool_use_id: 'b', content: 'y' }])])
  expect(Object.keys(both.ledger.calls)).toEqual(['b'])
  expect(EMPTY_LEDGER).toEqual({ calls: {} }) // never written to
})

test('the columns sum to the window, statics itemized, the rest untraced', () => {
  const table: Any = buildTable(breakdown([used('System prompt', 4_000), used('Skills', 700), used('MCP tools', 300), used('Memory files', 200), used('Agents', 100), used('Messages', 10_000), { name: 'Free', kind: 'free', tokens: 9 }, { name: 'MCP tools (deferred)', kind: 'deferred', tokens: 5_000 }], {
    skills: { skillFrontmatter: [{ name: 'small', tokens: 200 }, { name: 'big', tokens: 500 }] },
    mcpTools: [{ name: 'mcp__s__a', serverName: 's', tokens: 100, isLoaded: true }, { name: 'mcp__s__b', serverName: 's', tokens: 200, isLoaded: true }, { name: 'mcp__s__c', serverName: 's', tokens: 5_000, isLoaded: false }],
    memoryFiles: [{ path: '/m/CLAUDE.md', tokens: 200 }], agents: [{ agentType: 'reviewer', tokens: 100 }],
  }) as Any, { a: tally('tool', 'Bash', 8_000, 3), b: tally('skill', 'small', 4_000, 1, true), c: tally('mcp', 's', 400), d: tally('agent', 'reviewer', 40), e: tally('injection', 'reminder', 400, 0), f: tally('prompt', 'prompt', 40, 0) })
  expect(table.total).toBe(15_300)
  expect(table.scale).toBe(1)
  expect(table.nodes.map((one: Any) => one.key)).toEqual(['system', 'skill', 'mcp', 'memory', 'agent', 'tool', 'injection', 'conversation', 'unattributed'])
  expect(table.nodes.reduce((sum: number, one: Any) => sum + one.static + one.active, 0)).toBe(15_300)
  expect(nodeOf(table, 'system').static).toBe(4_000)
  expect(nodeOf(table, 'mcp')).toMatchObject({ static: 300, active: 100 }) // deferred schemas are outside the window
  const skills = nodeOf(table, 'skill')
  expect(skills).toMatchObject({ static: 700, active: 1_000, calls: 1, isInferred: true })
  expect(skills.children.map((one: Any) => [one.label, one.static, one.active])).toEqual([['small', 200, 1_000], ['big', 500, 0]])
  expect(nodeOf(table, 'tool')).toMatchObject({ active: 2_000, calls: 3, isInferred: false })
  expect(nodeOf(table, 'unattributed')).toMatchObject({ label: 'Untraced earlier rows', active: 10_000 - 2_000 - 1_000 - 100 - 10 - 100 - 10 })
})

test('estimates shrink to fit Messages and never grow', () => {
  expect(reconcile(2_000, 1_000)).toBe(0.5)
  expect(reconcile(500, 1_000)).toBe(1)
  expect(reconcile(0, 0)).toBe(1)
  const table: Any = buildTable(breakdown([used('System prompt', 10), used('Messages', 1_000)]) as Any, { a: tally('tool', 'Bash', 6_000), b: tally('tool', 'Read', 2_000) })
  expect(table.scale).toBe(0.5)
  expect(nodeOf(table, 'tool').children.map((one: Any) => one.active)).toEqual([750, 250])
  expect(nodeOf(table, 'unattributed')).toBeUndefined()
})

test('a server\'s schema and calls share the row /mcp names it by', () => {
  const tools = [{ name: 'mcp__claude_ai_Mail__send', serverName: 'claude.ai Mail', tokens: 10, isLoaded: true }, { name: 'mcp__lin__x', serverName: 'Lin', tokens: 9, isLoaded: false }]
  expect(mcpServerNames({ mcpTools: tools })).toEqual({ claude_ai_Mail: 'claude.ai Mail', lin: 'Lin' })
  expect(mcpServerNames({ mcpTools: [], mcpServers: { a: 'B' } })).toEqual({ a: 'B' })
  const table: Any = buildTable(breakdown([used('Messages', 1_000)], { mcpTools: tools }) as Any, { a: tally('mcp', 'claude_ai_Mail', 400), b: tally('mcp', 'other', 4) })
  expect(nodeOf(table, 'mcp').children.map((one: Any) => one.label)).toEqual(['claude.ai Mail', 'other'])
})

test('Conversation rows name their source', () => {
  expect(conversationLabel('prompt', 'prompt')).toBe('prompt')
  expect(conversationLabel('assistant', 'text')).toBe('assistant text')
  expect(conversationLabel('hook', 'hook-context')).toBe('hook hook-context')
  expect(conversationLabel('other', 'command')).toBe('other command')
  expect(conversationLabel('injection', 'reminder')).toBeUndefined()
  expect(conversationLabel('tool', 'Bash')).toBeUndefined()
})

test('rebasing keeps only what landed since', () => {
  const before = { a: tally('tool', 'Bash', 100, 2), b: tally('tool', 'Read', 50, 1), c: tally('tool', 'Grep', 5, 1) }
  const now = { a: tally('tool', 'Bash', 130, 3), b: tally('tool', 'Read', 50, 1), c: tally('tool', 'Grep', 5, 2), d: tally('tool', 'New', 7, 1) }
  const left: Any = rebaseTally(now, before)
  expect(Object.keys(left)).toEqual(['a', 'c', 'd'])
  expect(left.a).toMatchObject({ chars: 30, calls: 1 })
  expect(left.d).toMatchObject({ chars: 7, calls: 1 })
})

// --- Through the hooks, read back with /xray-mod-attribution ---
const lineOf = (table: string, name: string) => (table.split('\n').find(line => line.includes(name)) ?? '').trim().replace(/\s+/g, ' ')

test('the command counts calls once, sums their text and shows three items a group', async ($, on) => {
  const lab = stand($, on)
  await lab.call('r1', 'Read', { file_path: 'a' }, 'x'.repeat(7_983)) // with its input: 8,000 chars
  await lab.call('r2', 'Read', { file_path: 'a' }, 'x'.repeat(3_983))
  for (const [index, tool] of ['Bash', 'Grep', 'Glob'].entries()) await lab.call(`o${index}`, tool, {}, 'y'.repeat(398 + index * 400))
  const table = await lab.run('xray-mod-attribution')
  expect(table.split('\n')[0]).toMatch(/^tokens\s+static\s+active$/)
  expect(lineOf(table, 'Read')).toBe('· Read — 3.0k ×2')
  expect(lineOf(table, 'Built-in tools')).toBe('▾ Built-in tools — 3.6k ×5')
  expect(table).toContain('Glob')
  expect(table).not.toContain('Bash') // the fourth, smallest item
  expect(table).toContain('sum 53.0k of 53.0k used · active ≈ chars÷4')
  expect(table).not.toContain('scaled')
  expect(lab.world.counts.at(-1)).toBe('full')
})

test('a subagent\'s rows stay out of the table and out of the main call links', async ($, on) => {
  const lab = stand($, on)
  await lab.ask('s', 'Skill', { skill: 'commit' })
  await lab.answer('s', 'Skill', 'Launching')
  await lab.call('sub', 'Grep', {}, 'z'.repeat(90_000), 'agent-1')
  await lab.store({ door: 'tool-message', origin: { kind: 'tool', tool: 'Skill' }, message: { type: 'user', role: 'user', isMeta: true, content: [{ type: 'text', text: 'b'.repeat(20_000) }] } })
  const table = await lab.run('xray-mod-attribution')
  expect(table).not.toContain('Grep')
  expect(lineOf(table, 'commit')).toBe('· commit — 5.0k ×1 ~')
})

test('a queued prompt is not counted twice', async ($, on) => {
  const lab = stand($, on)
  await lab.store({ door: 'queue', origin: { kind: 'person' }, message: { type: 'user', role: 'user', content: [{ type: 'text', text: 'q'.repeat(8_000) }] } })
  await lab.prompt('q'.repeat(8_000))
  expect(lineOf(await lab.run('xray-mod-attribution'), 'Conversation')).toBe('▾ Conversation — 2.0k')
})

for (const [name, answer, isKept] of [['stands', undefined, false], ['has an empty skip', (e: Any) => ({ messages: e.messages, skip: undefined }), false], ['was skipped', () => ({ skip: 'nothing to do' }), true]] as const) {
  test(`a compaction that ${name} ${isKept ? 'leaves' : 'rebases'} the table`, async ($, on) => {
    const lab = stand($, on, { messages: 120_000, compact: answer as Any })
    await lab.call('old', 'Bash', {}, 'x'.repeat(400_000))
    lab.world.messages = isKept ? 120_000 : 6_000
    await lab.compact()
    await lab.call('new', 'Read', {}, 'y'.repeat(3_998))
    const table = await lab.run('xray-mod-attribution')
    expect(table.includes('Bash')).toBe(isKept)
    expect(lineOf(table, 'Read')).toBe('· Read — 1.0k ×1')
    expect(table).not.toContain('scaled')
    expect(lineOf(table, 'Untraced')).toBe(isKept ? 'Untraced earlier rows — 19.0k' : 'Untraced earlier rows — 5.0k')
  })
}

test('a compaction prepared ahead, or a subagent\'s own, changes nothing', async ($, on) => {
  const lab = stand($, on)
  await lab.call('old', 'Bash', {}, 'x'.repeat(4_000))
  const counts = lab.world.counts.length
  await lab.compact({ trigger: 'precompute' })
  await lab.compact({ agentId: 'agent-1' })
  expect(lab.world.counts.length).toBe(counts)
  expect(await lab.run('xray-mod-attribution')).toContain('Bash')
})

test('what lands while a compaction runs is kept', async ($, on) => {
  const lab = stand($, on)
  await lab.call('old', 'Bash', {}, 'x'.repeat(4_000))
  lab.world.compact = async (e: Any) => (await lab.say('s'.repeat(8_000)), { messages: e.messages })
  await lab.compact()
  const table = await lab.run('xray-mod-attribution')
  expect(table).not.toContain('Bash')
  expect(lineOf(table, 'assistant text')).toBe('· assistant text — 2.0k')
})

test('overshooting estimates are scaled, and the sum line says by how much', async ($, on) => {
  const lab = stand($, on, { messages: 1_000 })
  await lab.call('b', 'Bash', {}, 'x'.repeat(7_998))
  const table = await lab.run('xray-mod-attribution')
  expect(table).toContain('sum 4.0k of 4.0k used · active ≈ chars÷4, scaled ×0.50 to fit Messages')
  expect(table).not.toContain('Untraced')
})

test('no measured window yet is said plainly', async ($, on) => {
  const lab = stand($, on, { usage: () => undefined })
  expect(await lab.run('xray-mod-attribution')).toContain('No breakdown yet')
})
