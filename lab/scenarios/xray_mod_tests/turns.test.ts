// The Turns tab and its step viewport; the Messages tab.
import { expect } from 'claude-code/testing'
import { blocks, body, clients, drawnIn, labels, lineRows, lineTexts, press, range, screen, settle, stand, test, texts, viewport } from './lab.kit'

type Any = any
const long = Array.from({ length: 20 }, (_, index) => `plan line ${index + 1}`).join('\n')
// One finished turn: step 0 reads a file, step 1 answers.
const twoSteps = async (lab: Any, between?: () => Promise<unknown>) => {
  await lab.start('t1', 'read the plan')
  await lab.prompt('read the plan')
  await lab.step('t1', 0)
  await lab.call('r1', 'Read', { file_path: 'PLAN.md' }, long)
  await between?.()
  await lab.step('t1', 1)
  await lab.say('It has **20** lines.')
  await lab.complete('t1', 2_500)
  await settle()
}
const openTurns = async (lab: Any, surface = 'terminal', columns = 100, offset = 0) => {
  const ui = await lab.open(surface, columns, offset)
  await ui.press({ key: 'tab-turns' })
  return ui
}

test('with no turns the tab says when they start', async ($, on) => {
  const ui = await openTurns(stand($, on))
  expect(await lineTexts(ui)).toEqual(['No turns yet: the ledger starts with the next turn.'])
  await ui.unmount()
})

for (const surface of ['terminal', 'mobile']) {
  test(`on ${surface} a turn opens to its steps and a step to its own rows`, async ($, on) => {
    const lab = stand($, on)
    await twoSteps(lab)
    const ui = await openTurns(lab, surface)
    let all = await screen(ui)
    expect(all).toContain('▸ 2.5s · answer · read the plan')
    expect(all).not.toContain('newest turn first') // one turn has no order
    expect(all).not.toContain('uncached')
    await press(ui, 'turn/t1')
    all = await screen(ui)
    expect(all).toContain('▾ 2.5s · answer · read the plan')
    expect(all).toMatch(/step\s+uncached\s+write\s+read\s+out\s+added\s+time\s+tools/)
    expect(all).toMatch(/total\s+2\s+0\s+0\s+2/)
    await press(ui, 'turn/t1/0')
    all = await screen(ui)
    expect(all).toContain('step 0 · what it added')
    expect(all).toContain('Read · input')
    expect(all).not.toContain('It has')
    expect(all).toContain('  "added" also counts engine injections')
    await press(ui, 'turn/t1/1')
    all = await screen(ui)
    expect(all).toContain('step 1 · what it added')
    expect(all).toContain('It has **20** lines.')
    expect(all).not.toContain('Read · input')
    if (surface === 'terminal') expect((await clients(ui)).find(one => one.key === 'step')?.props.height).toBe(4) // title, two rows, foot
    else expect(await labels(ui)).not.toContain('▼ page')
    await press(ui, 'turn/t1/1')
    expect(await screen(ui)).not.toContain('what it added')
    await ui.unmount()
  })
}

test('several turns run newest first and say so', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  await lab.start('t2', 'and again')
  const ui = await openTurns(lab)
  expect(await lineTexts(ui)).toEqual(['newest turn first', '▸ running · … · and again', '▸ 2.5s · answer · read the plan'])
  expect(await labels(ui)).toContain('Turns (2)')
  await ui.unmount()
})

test('in a narrow pane the lines pan together, and phones get them cut', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  const ui = await openTurns(lab, 'terminal', 30)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0')
  const all = await blocks(ui)
  expect(all).toHaveLength(2) // above and below the open step
  await ui.key({ key: 'right', in: all[0]!.key })
  expect((await blocks(ui)).map(block => block.props.column)).toEqual([8, 8])
  await ui.resize({ columns: 28, rows: 14, in: 'step' })
  const [title] = await drawnIn(ui, 'step')
  expect(title!.endsWith('[open] [copy]')).toBe(true)
  expect(title!.length).toBeLessThanOrEqual(28)
  await ui.unmount()
  const phone = await lab.mount('mobile', 30)
  expect((await texts(phone)).filter(text => text.startsWith('total') || text.startsWith('step ')).every(text => text.length <= 30)).toBe(true)
  await phone.unmount()
})

test('the wheel moves an open step, only over its own rows, wherever the pane stands', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  let ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0') // head 4, turn, step head, step 0, title: the body starts at row 8
  expect(await lab.wheel(8, 3)).toBe(false)
  expect((await range(ui, 'step'))?.split('/')[0]).toBe('4-15')
  expect(await lab.wheel(19, 1)).toBe(false)
  expect(await lab.wheel(20, 1)).toBe(true)
  await press(ui, 'turn/t1/1') // two rows only
  expect((await range(ui, 'step'))?.split('/')[0]).toBe('1-2')
  expect(await lab.wheel(13, 1)).toBe(true)
  await press(ui, 'turn/t1/0')
  expect((await range(ui, 'step'))?.split('/')[0]).toBe('1-12') // each step from its own top
  await ui.unmount()
  ui = await lab.mount('terminal', 100, 5) // drawn already scrolled, no scroll event yet
  expect(await lab.wheel(8, 3)).toBe(false)
  expect((await range(ui, 'step'))?.split('/')[0]).toBe('4-15')
  await ui.unmount()
})

test('another loop\'s row is no anchor, and its words are no part of the step', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab, () => lab.store({ agentId: 'a', door: 'response', origin: { kind: 'model', model: 'm' }, message: { type: 'assistant', role: 'assistant', content: [{ type: 'text', text: 'inner' }] } }))
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0')
  expect(await body(ui, 'step')).toContain('Read · input')
  await ui.unmount()
})

test('a step ends where the next begins, even when that row is no longer listed', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  await lab.start('t2', 'later')
  await lab.prompt('later words')
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/1')
  expect(await body(ui, 'step')).toBe('response\nIt has **20** lines.')
  await ui.unmount()
})

test('rows stored while a step is being read do not shorten it', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  let extra = 0
  lab.world.afterRead = () => { lab.world.rows.push({ role: 'user', text: 'later', toolUses: [], uuid: `extra-${(extra += 1)}` }) }
  await press(ui, 'turn/t1/0')
  expect(await body(ui, 'step')).toContain('Read · result')
  await press(ui, 'turn/t1/1')
  expect(await body(ui, 'step')).toBe('response\nIt has **20** lines.')
  await ui.unmount()
})

test('a step whose end row is no longer listed still ends there', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  await lab.say('of the next turn')
  const [, , , answer] = lab.world.rows
  // The engine still anchors on a row it no longer lists: read by its old place, never shown.
  const place = lab.world.rows.indexOf(answer)
  const { uuid } = answer
  lab.world.rows[place] = { ...answer, uuid: 'renamed' }
  const find = lab.world.rows.findIndex
  lab.world.rows.findIndex = function (test: Any) { const at = find.call(this, test); return at === -1 && test({ uuid }) ? place : at }
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/1')
  expect(await body(ui, 'step')).toBe('response\nIt has **20** lines.')
  await ui.unmount()
})

test('a turn that never ended stops at the next turn\'s first step', async ($, on) => {
  const lab = stand($, on)
  await lab.start('t1', 'first')
  await lab.prompt('first')
  await lab.step('t1', 0)
  await lab.say('answer one')
  await lab.start('t2', 'second')
  await lab.prompt('second')
  await lab.step('t2', 0)
  await lab.say('answer two')
  await lab.complete('t2')
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0')
  expect(await body(ui, 'step')).toContain('answer one')
  expect(await body(ui, 'step')).not.toContain('answer two')
  await ui.unmount()
})

test('a running step grows as rows land', async ($, on) => {
  const lab = stand($, on)
  await lab.start('t1', 'go')
  await lab.prompt('go')
  await lab.step('t1', 0)
  await lab.say('part one')
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0')
  await lab.say('part two')
  expect(await body(ui, 'step')).toContain('part two')
  await ui.unmount()
})

test('rows lost to a compaction are said to be gone; a passing refusal clears on reopening', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  lab.world.denied = true
  await press(ui, 'turn/t1/0')
  expect(await body(ui, 'step')).toContain('No longer in the transcript')
  lab.world.denied = false
  await press(ui, 'turn/t1/0')
  await press(ui, 'turn/t1/0')
  expect(await body(ui, 'step')).toContain('Read · input')
  lab.world.rows = []
  await lab.compact()
  expect(await body(ui, 'step')).toContain('No longer in the transcript')
  await ui.unmount()
})

test('a step from before anchors were kept says so', async ($, on) => {
  const lab = stand($, on)
  await lab.start('t1', 'go') // no row stored yet: the step has nothing to anchor on
  await lab.step('t1', 0)
  await lab.complete('t1')
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0')
  expect(await body(ui, 'step')).toContain('Not recorded')
  await ui.unmount()
})

test('hidden tabs read nothing', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  const ui = await openTurns(lab)
  await press(ui, 'turn/t1')
  await press(ui, 'turn/t1/0')
  await ui.press({ key: 'tab-window' })
  await ui.unmount()
  const reads = lab.world.reads.length
  const wide = await lab.mount('terminal', 90)
  await lab.say('more')
  await wide.drawn()
  expect(lab.world.reads.length).toBe(reads)
  await wide.unmount()
})

test('a press left from one tab does not run on the other', async ($, on) => {
  const lab = stand($, on)
  await twoSteps(lab)
  const ui = await openTurns(lab)
  expect((await lineRows(ui)).every(row => row.press === undefined || row.press.startsWith('turn/'))).toBe(true)
  await ui.unmount()
})

test('a turn of hundreds of steps draws its top within the engine\'s limit', async ($, on) => {
  // The ledger handed over ready-made: running 900 steps here would take half a minute.
  const steps = Array.from({ length: 900 }, (_, index) => ({ index, startedAt: 0, endedAt: 1_000, usage: null, tools: ['Read'], tallyAtStart: 0 }))
  const ledger = [{ turnId: 't1', startedAt: 0, prompt: 'long', steps, durationMs: 1_000, reason: 'answer', tallyAtEnd: 0 }]
  ;(on as Any)('state.get', (_: Any, e: Any, next: Any) => (JSON.stringify(e).includes('"turns"') ? { value: { value: ledger, version: 1 } } : next(e)))
  const lab = stand($, on)
  for (const surface of ['terminal', 'mobile']) {
    const ui = await openTurns(lab, surface, 60)
    if (surface === 'terminal') await press(ui, 'turn/t1')
    expect(await screen(ui)).toMatch(/… \d+ more lines not drawn/)
    expect(JSON.stringify(await ui.drawn()).length).toBeLessThan(100_000)
    expect(await labels(ui)).toContain('Window')
    await ui.unmount()
  }
})

// --- Messages ---
const fill = async (lab: Any, from: number, to: number) => { for (let index = from; index <= to; index += 1) await lab.call(`c${index}`, 'Bash', { n: index }, `out ${index}`) }
const atEnd = async (ui: Any) => { const view = await viewport(ui, 'messages'); return view.startLine + view.rows.length === view.total }

test('Messages follows the end, lets go when scrolled up, and follows again', async ($, on) => {
  const lab = stand($, on)
  const ui = await lab.open()
  await ui.press({ key: 'tab-messages' })
  expect(await body(ui, 'messages')).toBe('No messages yet.')
  await fill(lab, 1, 35) // seventy rows: more than one read
  await settle()
  expect(await viewport(ui, 'messages')).toMatchObject({ title: 'transcript · oldest first · last 60', height: 20 })
  expect(await atEnd(ui)).toBe(true)
  expect(await body(ui, 'messages')).toContain('out 35')
  expect(lab.world.reads.at(-1)).toMatchObject({ last: 60 })
  expect(await lab.wheel(4, -6)).toBe(true) // the title row is the pane's
  expect(await lab.wheel(5, -6)).toBe(false)
  expect(await atEnd(ui)).toBe(false)
  const held = await body(ui, 'messages')
  await fill(lab, 36, 37)
  await settle()
  expect(await body(ui, 'messages')).toBe(held) // the text does not slide under the reader
  expect(await lab.wheel(24, 999)).toBe(false)
  await fill(lab, 38, 38)
  await settle()
  expect(await atEnd(ui)).toBe(true)
  expect(await body(ui, 'messages')).toContain('out 38')
  await lab.wheel(5, -6)
  await ui.press({ key: 'tab-turns' })
  await ui.press({ key: 'tab-messages' }) // coming back follows again
  expect(await atEnd(ui)).toBe(true)
  await ui.unmount()
})

test('Messages reads afresh after a compaction, and says when it cannot read', async ($, on) => {
  const lab = stand($, on)
  await lab.say('old words')
  const ui = await lab.open()
  await ui.press({ key: 'tab-messages' })
  expect(await body(ui, 'messages')).toContain('old words')
  lab.world.rows = []
  await lab.compact()
  expect(await body(ui, 'messages')).toBe('No messages yet.')
  lab.world.denied = true
  await lab.say('unseen')
  expect(await body(ui, 'messages')).toContain("Can't read the transcript.")
  await ui.unmount()
})
