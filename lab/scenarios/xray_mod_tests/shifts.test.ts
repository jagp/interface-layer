// Counting: when, how exactly, what is logged, and the footer pill that shows it.
import { expect } from 'claude-code/testing'
import { addShift, advanceBaselines, diffRows, settleCount, summarize } from './register'
import { body, breakdown, labels, lineTexts, press, range, screen, settle, stand, test, texts, used, viewport } from './lab.kit'

type Any = any
const shifts = async (ui: Any) => (await body(ui, 'shifts')).split('\n').map(line => line.replace(/^\d\d:\d\d /, ''))
const systemGap = (lab: Any, gap = 600) => (detail: string) => breakdown([used('System prompt', detail === 'full' ? 40_000 : 40_000 + gap), used('Messages', lab.world.messages)])

test('a change is told per row, past the noise, and only for what fills the window', () => {
  const rows = (...pairs: [string, string, number][]) => pairs.map(([name, kind, tokens]) => ({ name, kind, tokens })) as Any
  const before = { rows: diffRows(rows(['Skills', 'used', 3_000], ['Messages', 'used', 10_000], ['Free', 'free', 9_000], ['Tools', 'deferred', 5_000]), null) }
  expect(before.rows.every(row => row.delta === 0)).toBe(true)
  const after = diffRows(rows(['Skills', 'used', 2_900], ['Messages', 'used', 10_099], ['Free', 'free', 1], ['Tools', 'deferred', 7_500], ['New', 'used', 800]), before)
  expect(after.map(row => row.delta)).toEqual([-100, 99, -8_999, 2_500, 0])
  expect(summarize(after)).toBe('Skills -100, Tools +2.5k')
})

test('two ways of counting never report one change twice', () => {
  const row = (tokens: number, delta = 0): Any => ({ name: 'M', kind: 'used', tokens, delta })
  const bare = (tokens: number): Any => ({ name: 'M', kind: 'used', tokens })
  expect(advanceBaselines({ full: [row(10)], summary: [row(15)] }, 'full', [row(110, 100)])).toEqual({ full: [row(110)], summary: [row(115)] })
  expect(settleCount({}, 'full', [bare(100)], [bare(105)])).toEqual({ rows: [row(100)], baselines: { full: [row(100)], summary: [row(105)] } })
  expect(settleCount({ summary: [row(50)] }, 'full', [bare(100)], [bare(105)]).rows).toEqual([row(100, 55)])
  expect(settleCount({ full: [row(50)] }, 'full', [bare(100)], [bare(105)]).rows).toEqual([row(100, 50)])
  expect(settleCount({ full: [row(50)] }, 'summary', [bare(100)])).toEqual({ rows: [row(100)], baselines: { full: [row(50)] } })
})

test('the log keeps twelve entries, one for a subagent\'s whole run', () => {
  const step = (agentId: string, at: number): Any => ({ at, cause: `s${at}`, changes: '', agentId })
  let log: Any[] = []
  for (let at = 0; at < 5; at += 1) log = addShift(log, step('a', at))
  log = addShift(addShift(addShift(log, step('b', 5)), { at: 6, cause: 'x', changes: '' }), { at: 7, cause: 'y', changes: '' })
  log = addShift(log, step('b', 8))
  expect(log.map(one => one.cause)).toEqual(['s4', 's5', 'x', 'y', 's8'])
  for (let at = 0; at < 20; at += 1) log = addShift(log, { at, cause: `n${at}`, changes: '' })
  expect([log.length, log[0].cause, log.at(-1).cause]).toEqual([12, 'n8', 'n19'])
})

test('each change is logged once, at its size, by what caused it', async ($, on) => {
  const lab = stand($, on, { messages: 10_000 })
  lab.world.usage = systemGap(lab)
  await lab.run('xrm')
  await lab.start('t1')
  await lab.step('t1', 0)
  await ($.tool as Any).call({ tool: 'Read', file_path: '/a/plan.md', tool_use_id: 'x' }).catch(() => undefined)
  lab.world.messages += 2_000
  await lab.step('t1', 1)
  await settle()
  lab.world.messages += 300
  await lab.end('t1')
  await lab.start('t2')
  await lab.step('t2', 0)
  lab.world.messages += 1_000
  await lab.end('t2')
  lab.world.messages = 3_000
  await lab.compact()
  const ui = await lab.open()
  const log = await shifts(ui)
  expect(log.slice(0, 3)).toEqual(['compaction (manual) → Messages -10.3k', 'turn end → Messages +1.0k', 'turn end → Messages +300'])
  expect(log[3]).toMatch(/ → Messages \+2\.0k$/)
  expect(log).toHaveLength(4)
  expect((await viewport(ui, 'shifts')).title).toBe('shifts · newest first')
  await ui.unmount()
})

test('counting two ways in turn logs nothing while nothing moves', async ($, on) => {
  const lab = stand($, on)
  lab.world.usage = systemGap(lab)
  for (const id of ['t1', 't2']) {
    await lab.start(id)
    await lab.step(id, 0)
    await lab.step(id, 1)
    await lab.end(id)
  }
  const ui = await lab.open()
  expect(await viewport(ui, 'shifts')).toBeUndefined()
  expect(await texts(ui)).toContain('None yet.')
  await ui.unmount()
})

test('a pane never opened still logs real sizes from the first tool turn on', async ($, on) => {
  const lab = stand($, on, { messages: 10_000 })
  lab.world.usage = systemGap(lab)
  for (const [id, middle, last] of [['t1', 10_000, 300], ['t2', 1_500, 200]] as const) {
    await lab.start(id)
    await lab.step(id, 0)
    lab.world.messages += middle
    await lab.step(id, 1)
    await settle()
    lab.world.messages += last
    await lab.end(id)
  }
  const ui = await lab.open()
  expect(await shifts(ui)).toEqual(['turn end → Messages +200', 'between requests → Messages +1.5k', 'turn end → Messages +300'])
  await ui.unmount()
})

test('an unchanged compaction is still logged', async ($, on) => {
  const lab = stand($, on)
  await lab.run('xrm')
  await lab.compact({ trigger: 'auto' })
  expect(lab.world.counts.at(-1)).toBe('full') // a settled count is the exact one
  const ui = await lab.open()
  expect(await shifts(ui)).toEqual(['compaction (auto) → no change'])
  await ui.unmount()
})

test('subagent steps log as one line and start no count', async ($, on) => {
  const lab = stand($, on)
  await lab.run('xrm')
  const counts = lab.world.counts.length
  for (let index = 0; index < 5; index += 1) await lab.step('sub', index, { agentId: 'a', messageCount: index + 2 })
  await settle()
  expect(lab.world.counts.length).toBe(counts)
  const ui = await lab.open()
  expect(await shifts(ui)).toEqual(['subagent step 4 → 6 msgs, own window'])
  await ui.unmount()
})

for (const surface of ['terminal', 'mobile']) {
  test(`on ${surface} the log scrolls in place and returns to its top for a new shift`, async ($, on) => {
    const lab = stand($, on)
    for (let index = 0; index < 12; index += 1) await lab.step('sub', index, { agentId: `a${index}` })
    const ui = await lab.open(surface, 100, 5)
    const top = async () => surface === 'terminal' ? range(ui, 'shifts') : /\d+–\d+\/\d+/.exec((await texts(ui)).find(text => text.startsWith('▾ shifts')) ?? '')?.[0]
    const below = surface === 'terminal' ? 1 : 2 // the frame's foot, and a phone's buttons
    const last = 79 - below
    expect(await lab.wheel(last - 6, 1)).toBe(true)
    expect(await lab.wheel(last + 1, 1)).toBe(true)
    expect(await lab.wheel(last - 5, 1)).toBe(false)
    expect(await lab.wheel(last, 1)).toBe(false)
    expect((await top())?.replace('–', '-')).toBe('3-8/12')
    await lab.step('sub', 12, { agentId: 'a11' }) // the same agent: its line updates, the view stays
    expect((await top())?.replace('–', '-')).toBe('3-8/12')
    await lab.step('sub', 13, { agentId: 'new' })
    expect((await top())?.replace('–', '-')).toBe('1-6/12')
    expect(await screen(ui)).toContain('subagent step 13')
    await ui.unmount()
  })
}

test('a log that fits leaves the wheel to the pane', async ($, on) => {
  const lab = stand($, on)
  for (let index = 0; index < 3; index += 1) await lab.step('sub', index, { agentId: `a${index}` })
  const ui = await lab.open()
  expect(await lab.wheel(77, 1)).toBe(true)
  await ui.unmount()
})

// The static column: exact when settled, held through a turn, honest once it moves.
const twoWays = (lab: Any, loaded: { tokens: number }, listsEmpty = true) => (detail: string) => {
  const file = detail === 'full' ? 500 : 3_900 // the quick count reads a memory file differently
  return breakdown([used('System prompt', 3_000), used('Memory files', file), ...(loaded.tokens || listsEmpty ? [used('MCP tools', loaded.tokens)] : []), used('Messages', lab.world.messages)], {
    mcpTools: loaded.tokens ? [{ name: 'mcp__todo__add', serverName: 'todo', tokens: loaded.tokens, isLoaded: true }] : [], memoryFiles: [{ path: '/m/CLAUDE.md', tokens: file }],
  })
}
for (const listsEmpty of [true, false]) {
  test(`mid-turn the exact statics hold until one moves (${listsEmpty ? 'listed at zero' : 'first listed'} mid-turn)`, async ($, on) => {
    const lab = stand($, on, { messages: 10_000 })
    const loaded = { tokens: 0 }
    lab.world.usage = twoWays(lab, loaded, listsEmpty)
    const ui = await lab.open()
    expect(lab.world.counts).toEqual(['full', 'summary']) // the second seeds the quick count's own baseline
    const line = async (name: string) => (await lineTexts(ui)).find(text => text.includes(name))?.trim().replace(/\s+/g, ' ')
    await lab.start('t1')
    await lab.step('t1', 0)
    for (const [index, messages, total] of [[1, 12_000, '15.5k'], [2, 13_000, '16.5k']] as const) {
      lab.world.messages = messages
      await lab.step('t1', index)
      await settle()
      expect(lab.world.counts.at(-1)).toBe('summary')
      expect(await line('Memory files')).toBe('▸ Memory files 500 —')
      expect(await line('System prompt')).toBe('System prompt & tools 3.0k —')
      expect(await line('sum ')).toBe(`sum ${total} of ${total} used · active ≈ chars÷4`)
      expect((await texts(ui))[0]).toMatch(new RegExp(`^${total} / 200\\.0k \\([78]%\\)`)) // the table's own total, not the quick count's
    }
    loaded.tokens = 3_200
    await lab.step('t1', 3)
    await settle()
    expect(await line('MCP servers')).toBe('▸ MCP servers 3.2k —')
    expect(await line('System prompt')).toBe('System prompt & tools 3.0k —')
    expect(await line('sum ')).toContain("static ≈ est. until the turn's full count")
    await lab.end('t1')
    expect(lab.world.counts.at(-1)).toBe('full')
    expect(await line('Memory files')).toBe('▸ Memory files 500 —')
    expect(await line('sum ')).not.toContain('est.')
    // a later turn's estimate marks the live window, not the past one
    await lab.start('t2')
    await lab.step('t2', 0)
    loaded.tokens = 9_000
    await lab.step('t2', 1)
    await settle()
    expect(await line('sum ')).toContain('static ≈ est.')
    await ui.press({ key: 'scrub-older' })
    expect(await line('sum ')).not.toContain('est.')
    await ui.unmount()
  })
}

test('before any exact count the statics are marked as estimates', async ($, on) => {
  const lab = stand($, on)
  await lab.start('t1')
  await lab.step('t1', 0)
  await lab.step('t1', 1)
  await settle()
  expect(lab.world.counts).toEqual(['summary'])
  const ui = await lab.mount()
  expect(await screen(ui)).toContain('static ≈ est.')
  await ui.unmount()
})

test('a first count that fails says why, and the next that lands clears it', async ($, on) => {
  const lab = stand($, on, { usage: () => { throw new Error('usage is down') } })
  const empty = await lab.mount()
  expect(await texts(empty)).toEqual(['Measuring…'])
  await empty.unmount()
  const ui = await lab.open()
  expect((await texts(ui)).join('')).toContain("Couldn't count the window")
  lab.world.usage = undefined
  await lab.run('xrm')
  expect((await texts(ui))[0]).toContain('53.0k / 200.0k')
  await ui.unmount()
})

const pill = async ($: Any) => $.ui.mount({ plugin: 'xray-mod', surface: 'terminal', component: 'SessionMode', props: {} })

test('the footer pill turns its wave while counting, then shows the fill and opens the pane', async ($, on) => {
  let land = () => {}
  const lab = stand($, on, { usage: () => new Promise(done => { land = () => done(breakdown([used('Messages', 142_000)])) }) })
  const ui = await pill($)
  expect(await labels(ui)).toEqual(['⋐∿⋑ context'])
  void ui.press({ key: 'xray-mod' })
  await settle()
  expect(lab.world.opens.at(-1)?.id).toBe('xray-mod')
  expect(await labels(ui)).toEqual(['⋐∽⋑ context'])
  land()
  await settle()
  land()
  await settle()
  expect(await labels(ui)).toEqual(['⋐∿⋑ 71%'])
  await ui.unmount()
})

test('a failed count leaves the pill still', async ($, on) => {
  const lab = stand($, on, { usage: () => { throw new Error('no') } })
  await lab.run('xrm')
  const ui = await pill($)
  expect(await labels(ui)).toEqual(['⋐∿⋑ context'])
  await ui.unmount()
})

test('both commands open the pane, and say so only when it is drawn', async ($, on) => {
  const lab = stand($, on)
  expect(await lab.run('xray-mod')).toBe('Opened; count running.')
  expect(await lab.run('xrm')).toBe('Opened; count running.')
  lab.world.placed = { isPlaced: false, reason: 'no surface' }
  expect(await lab.run('xrm')).toBe('Open but not drawn: no surface')
  expect(lab.world.opens.map(one => one.id)).toEqual(['xray-mod', 'xray-mod', 'xray-mod'])
})
