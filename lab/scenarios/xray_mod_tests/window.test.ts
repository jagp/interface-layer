// The Window tab: head, table, divider, pan, hover, scrub bar, links, limits.
import { expect } from 'claude-code/testing'
import { blocks, breakdown, clients, drawnIn, holding, labels, lineRows, lineTexts, lineWith, links, press, screen, stand, test, texts, used, viewport } from './lab.kit'

type Any = any
const skills = (...names: string[]) => ({ skills: { skillFrontmatter: names.map((name, index) => ({ name, tokens: 300 - index })) } })
const RULES = 'C:\\Users\\me\\My Rules\\CLAUDE.md'
const drag = async (ui: Any, key: string, from: number, to: number) => {
  for (const [type, x] of [['down', from], ['move', to], ['up', to]] as const) await ui.pointer({ type, x, y: 0, button: 'left', in: key })
}

for (const surface of ['terminal', 'desktop', 'mobile', 'vscode']) {
  test(`on ${surface} the pane heads with the window's fill and opens its groups`, async ($, on) => {
    const lab = stand($, on, { extra: { ...skills('commit', 'review'), autoCompactThreshold: 160_000 } })
    const ui = await lab.open(surface)
    expect(lab.world.opens[0]).toMatchObject({ id: 'xray-mod', title: 'Context' })
    expect((await texts(ui)).slice(0, 2)).toEqual(['53.0k / 200.0k (27%) · lab-model', 'autocompact at 160.0k'])
    expect((await labels(ui)).slice(0, 3)).toEqual(['Window', 'Turns (0)', 'Messages'])
    expect((await holding(ui, 'Window')).props.gap).toBe(1)
    expect((await clients(ui)).length > 0).toBe(surface === 'terminal' || surface === 'desktop')
    let all = await screen(ui)
    expect(all).toContain('▸ Skills')
    expect(all).not.toContain('commit')
    expect(all).toContain('sum 53.0k of 53.0k used · active ≈ chars÷4')
    expect(all).toContain('None yet.')
    expect(all).not.toContain('live window')
    await press(ui, 'skill')
    all = await screen(ui)
    expect(all).toContain('▾ Skills · largest first')
    expect(all.indexOf('commit')).toBeLessThan(all.indexOf('review'))
    await press(ui, 'skill')
    expect(await screen(ui)).not.toContain('commit')
    await ui.unmount()
  })
}

test('the tab in view is the primary button', async ($, on) => {
  const lab = stand($, on)
  const ui = await lab.open()
  const primary = async () => (await ui.findAll({ type: 'Button' })).filter((one: Any) => one.props.variant === 'primary').map((one: Any) => one.key)
  expect(await primary()).toEqual(['tab-window'])
  await ui.press({ key: 'tab-turns' })
  expect(await primary()).toEqual(['tab-turns'])
  await ui.press({ key: 'tab-messages' })
  expect(await primary()).toEqual(['tab-messages'])
  await ui.unmount()
})

test('the head stays four single rows in a narrow pane', async ($, on) => {
  const lab = stand($, on, { extra: { autoCompactThreshold: 160_000 } })
  const ui = await lab.open('terminal', 20)
  const [head, auto] = await ui.findAll({ type: 'Text' })
  expect(head.text).toHaveLength(20)
  expect(head.text.endsWith('…')).toBe(true)
  expect(auto.text).toBe('auto 160.0k')
  expect(auto.props).toMatchObject({ wrap: 'truncate-end', maxLines: 1 })
  expect(await labels(ui)).toContain('Msgs')
  await ui.unmount()
  const tiny = await lab.mount('terminal', 10)
  expect((await texts(tiny))[1]).toBe(' ') // a blank keeps the row
  await tiny.unmount()
})

test('a long open group closes from its foot, and items that open nothing look it', async ($, on) => {
  const lab = stand($, on, { extra: skills(...Array.from({ length: 12 }, (_, index) => `skill-${index}`)) })
  await lab.attach('reminder', 'x'.repeat(400))
  const ui = await lab.open()
  await press(ui, 'skill')
  await press(ui, 'injection')
  expect(await lineWith(ui, 'skill-3')).toMatchObject({ press: 'skill/skill-3' })
  expect((await lineWith(ui, 'skill-3')).text.startsWith('  ▸ skill-3')).toBe(true)
  expect((await lineWith(ui, 'skill-3')).dim).toBeUndefined()
  const plain = await lineWith(ui, 'reminder')
  expect(plain).toMatchObject({ dim: true })
  expect(plain.press).toBeUndefined()
  expect(plain.text.startsWith('  · reminder')).toBe(true)
  await press(ui, 'skill#close')
  expect(await lineWith(ui, 'skill-3')).toBeUndefined()
  await ui.unmount()
})

test('deferred rows sit under the table, outside the window', async ($, on) => {
  const lab = stand($, on, { usage: () => breakdown([used('System prompt', 3_000), used('Messages', 1_000), { name: 'MCP tools (deferred)', kind: 'deferred', color: 'x', tokens: 9_000 }]) })
  const ui = await lab.open()
  const rows = await lineTexts(ui)
  expect(rows.at(-1)).toMatch(/^□ MCP tools \(deferred\)\s+9\.0k \(outside window\)$/)
  expect(rows.at(-2)).toContain('sum 4.0k of 4.0k used')
  // on the table's own grid: its tokens end where the static column does, at any width
  const column = (list: string[]) => list.find(row => row.startsWith('□'))!.indexOf('9.0k') + 4 - (list.find(row => row.startsWith('tokens'))!.indexOf('static') + 6)
  expect(column(rows)).toBe(0)
  await ui.unmount()
  const narrow = await lab.mount('terminal', 40)
  expect(column(await lineTexts(narrow))).toBe(0)
  await narrow.unmount()
  const phone = await lab.mount('mobile', 40)
  const cut = (await texts(phone)).find(text => text.startsWith('□'))!
  expect(cut.length).toBeLessThanOrEqual(40)
  expect(column(await texts(phone))).toBe(0)
  await phone.unmount()
})

test('the divider drags the name column, a click on it resets, and other surfaces keep their fit', async ($, on) => {
  const lab = stand($, on, { extra: { ...skills('commit'), memoryFiles: [{ path: RULES, tokens: 5 }] } })
  const ui = await lab.open('terminal', 50)
  const [block] = await blocks(ui)
  expect(block!.props.divider).toBe(24)
  expect(block!.props.rows[0].text[24]).toBe('│')
  await drag(ui, block!.key, 24, 34)
  const wide = (await blocks(ui))[0]!.props
  expect(wide.divider).toBe(34)
  expect(wide.rows[0].text[34]).toBe('│')
  expect(wide.rows[1].text.slice(34, 43)).toBe('2.7k'.padStart(9))
  const phone = await lab.mount('mobile', 50)
  expect((await texts(phone)).find(text => text.startsWith('tokens'))?.length).toBe(24 + 18)
  expect((await texts(phone)).some(text => text.startsWith('tokens') && text.includes('│'))).toBe(false)
  await phone.unmount()
  await drag(ui, block!.key, 34, 8)
  expect((await blocks(ui))[0]!.props.rows.find((row: Any) => row.press === 'skill').reveal).toBeUndefined() // "Skills" still fits
  expect((await blocks(ui))[0]!.props.rows[1].reveal).toBe('System prompt & tools')
  expect((await blocks(ui))[0]!.props.rows.find((row: Any) => row.press === 'memory').reveal).toBe('Memory files')
  await drag(ui, block!.key, 8, 900)
  expect((await blocks(ui))[0]!.props.divider).toBe(60)
  await ui.pointer({ type: 'down', x: 60, y: 1, button: 'left', in: block!.key })
  await ui.pointer({ type: 'up', x: 60, y: 1, button: 'left', in: block!.key })
  expect((await blocks(ui))[0]!.props.divider).toBe(24)
  await ui.unmount()
})

test('the table pans by keys and drag, as far as its longest line, apart from the Turns tab', async ($, on) => {
  const lab = stand($, on, { extra: skills('commit') })
  await lab.start('t1', 'p'.repeat(60))
  await lab.complete('t1')
  const ui = await lab.open('terminal', 30)
  const [block] = await blocks(ui)
  await ui.resize({ columns: 30, rows: 20, in: block!.key })
  await ui.key({ key: 'right', in: block!.key })
  expect((await blocks(ui))[0]!.props.column).toBe(8)
  const drawn = await drawnIn(ui, block!.key)
  for (const [y, row] of (await lineRows(ui)).entries()) expect(drawn[y]).toBe(row.text.slice(8, 38))
  await drag(ui, block!.key, 5, -500)
  const { column, maxColumn, rows } = (await blocks(ui))[0]!.props
  expect(column).toBe(maxColumn)
  expect(maxColumn).toBe(Math.max(...rows.map((row: Any) => row.text.length)) - 30)
  await ui.press({ key: 'tab-turns' })
  expect((await blocks(ui))[0]!.props.column).toBe(0)
  await ui.key({ key: 'right', in: (await blocks(ui))[0]!.key })
  await ui.press({ key: 'tab-window' })
  expect((await blocks(ui))[0]!.props.column).toBe(maxColumn)
  await ui.unmount()
})

test('a pan stored in a narrow pane is held to a wide one\'s reach', async ($, on) => {
  const lab = stand($, on, { extra: skills('commit') })
  const ui = await lab.open('terminal', 30)
  await drag(ui, (await blocks(ui))[0]!.key, 5, -500)
  await ui.unmount()
  const wide = await lab.mount('terminal', 150)
  expect((await blocks(wide))[0]!.props.column).toBe(0)
  await wide.unmount()
})

test('a cut name shows whole in a box under the pointer, and goes with it', async ($, on) => {
  const long = 'a-skill-with-a-name-far-too-long-for-its-column'
  const lab = stand($, on, { extra: skills(long, 'short') })
  const ui = await lab.open('terminal', 50)
  await press(ui, 'skill')
  const [block] = await blocks(ui)
  const y = block!.props.rows.findIndex((row: Any) => row.reveal === long)
  expect(y).toBeGreaterThan(0)
  expect((await lineWith(ui, 'short')).reveal).toBeUndefined()
  const shown = async () => (await drawnIn(ui, block!.key)).some(text => text.includes(long.slice(0, 40)))
  expect(await shown()).toBe(false)
  await ui.pointer({ type: 'move', x: 5, y, in: block!.key })
  expect(await shown()).toBe(true)
  await ui.resize({ columns: 50, rows: 10, in: block!.key })
  expect((await drawnIn(ui, block!.key)).find(text => text.startsWith(long.slice(0, 40)))).toHaveLength(48) // padded: it covers the rows beneath
  await ui.pointer({ type: 'leave', x: 5, y, in: block!.key })
  expect(await shown()).toBe(false)
  await ui.unmount()
})

for (const [setting, href] of [['claudectl', 'claudectl://open/C:/Users/me/My%20Rules/CLAUDE.md'], ['os', 'file:///C:/Users/me/My%20Rules/CLAUDE.md'], ['vscode', 'file:///C:/Users/me/My%20Rules/CLAUDE.md'], [undefined, 'claudectl://open/C:/Users/me/My%20Rules/CLAUDE.md']] as const) {
  test(`a file link with jumpTarget ${setting ?? 'left at its default'}`, setting ? { options: { jumpTarget: setting } } : {}, async ($, on) => {
    const lab = stand($, on, { extra: { memoryFiles: [{ path: RULES, tokens: 5 }] }, files: { [RULES]: 'a rule' } })
    const ui = await lab.open()
    await press(ui, 'memory')
    expect(await links(ui)).toEqual([])
    await press(ui, `memory/${RULES}`)
    expect(await links(ui)).toEqual([href])
    await ui.unmount()
    const desktop = await lab.mount('desktop')
    expect(await links(desktop)).toEqual([]) // only a terminal opens a local link
    expect(await screen(desktop)).not.toContain('open the file:')
    await desktop.unmount()
  })
}

for (const [surface, name] of [['terminal', ''], ['mobile', ''], ['terminal', 'long-'.repeat(20)]] as const) {
  test(`on ${surface} hundreds of open ${name && 'long-named '}rows draw their top within the engine's limit`, async ($, on) => {
    const lab = stand($, on, { extra: skills(...Array.from({ length: 900 }, (_, index) => `skill-${name}${index}`)) })
    const ui = await lab.open(surface, surface === 'mobile' ? 40 : 60) // on a phone each line weighs most when it is short
    await press(ui, 'skill')
    const all = await screen(ui)
    expect(all).toContain('skill-')
    expect(all).toMatch(/… \d+ more lines not drawn/)
    expect(await labels(ui)).toContain('Window')
    expect(JSON.stringify(await ui.drawn()).length).toBeLessThan(100_000)
    await ui.unmount()
  })
}

// --- Past windows ---
const deferredToo = (lab: Any) => () => breakdown([used('System prompt', 3_000), used('Messages', lab.world.messages), { name: 'Deferred', kind: 'deferred', color: 'x', tokens: 900 }], { memoryFiles: [{ path: RULES, tokens: 5 }] })
const turn = async (lab: Any, id: string, messages: number, text = id) => {
  await lab.start(id, text)
  await lab.step(id, 0)
  lab.world.messages = messages
  await lab.end(id)
}

test('the scrub bar steps through past turns and back to live', async ($, on) => {
  const lab = stand($, on, { messages: 10_000 })
  lab.world.usage = deferredToo(lab)
  await turn(lab, 't1', 20_000, 'read the plan')
  await turn(lab, 't2', 45_000, 'fix the bug')
  lab.world.messages = 50_000
  const ui = await lab.open()
  await press(ui, 'memory')
  expect(await screen(ui)).toContain('live window')
  expect((await holding(ui, '◂ older')).props.gap).toBe(1)
  await ui.press({ key: 'scrub-older' })
  let all = await screen(ui)
  expect(all).toMatch(/past · \d\d:\d\d · \+25\.0k · fix the bug/)
  expect(all).toContain('48.0k / 200.0k (24%)')
  expect(all).toContain('sum 48.0k of 48.0k used')
  expect(all).toContain('Deferred rows and shifts show in the live window.')
  expect(all).not.toContain('(outside window)')
  expect(all).not.toContain('None yet.')
  expect(await viewport(ui, 'shifts')).toBeUndefined()
  // the file now may not be the file then: its row opens nothing
  const file = await lineWith(ui, 'CLAUDE.md')
  expect(file).toMatchObject({ dim: true })
  expect(file.press).toBeUndefined()
  expect(file.text.startsWith('  · ')).toBe(true)
  await ui.press({ key: 'tab-turns' })
  expect((await texts(ui))[0]).toContain('53.0k / 200.0k') // the other tabs head with the live window
  await ui.press({ key: 'tab-window' })
  await ui.press({ key: 'scrub-older' })
  all = await screen(ui)
  expect(all).toMatch(/past · \d\d:\d\d · read the plan/)
  expect(await labels(ui)).not.toContain('◂ older')
  await ui.press({ key: 'scrub-newer' })
  expect(await screen(ui)).toContain('48.0k / 200.0k')
  await ui.press({ key: 'scrub-newer' })
  expect(await screen(ui)).toContain('live window')
  await ui.press({ key: 'scrub-older' })
  await ui.press({ key: 'scrub-live' })
  expect((await texts(ui))[0]).toContain('53.0k / 200.0k')
  await ui.unmount()
})

test('an open item closes for a past window, link and all', async ($, on) => {
  const lab = stand($, on, { files: { [RULES]: 'a rule' } })
  lab.world.usage = deferredToo(lab)
  await turn(lab, 't1', 20_000)
  const ui = await lab.open()
  await press(ui, 'memory')
  await press(ui, `memory/${RULES}`)
  expect(await viewport(ui, 'item')).toBeDefined()
  await ui.press({ key: 'scrub-older' })
  expect(await viewport(ui, 'item')).toBeUndefined()
  expect(await links(ui)).toEqual([])
  await ui.unmount()
})

test('a past window has no shift log for the wheel to move', async ($, on) => {
  const lab = stand($, on)
  await turn(lab, 't1', 20_000)
  for (let index = 0; index < 12; index += 1) await lab.step('sub', index, { agentId: `agent-${index}` })
  const ui = await lab.open()
  await ui.press({ key: 'scrub-older' })
  for (const row of [73, 78]) expect(await lab.wheel(row, 1)).toBe(true)
  await ui.unmount()
})

test('a cut scrub label carries its whole text for the pointer', async ($, on) => {
  const lab = stand($, on)
  await turn(lab, 't1', 20_000, 'a prompt long enough to be cut in a narrow pane')
  const ui = await lab.open('terminal', 30)
  await ui.press({ key: 'scrub-older' })
  const hidden = (await ui.findAll({ type: 'Box' })).find((box: Any) => box.props.display === 'none')
  expect(hidden?.props).toMatchObject({ position: 'absolute' })
  expect(JSON.stringify(await ui.drawn())).toMatch(/"hover":\{"display":"flex"\}/)
  expect((await texts(ui)).filter(text => text.startsWith('past ·')).map(text => text.length <= 30)).toEqual([true, false])
  await ui.unmount()
})

test('a turn\'s window is filed under that turn, even when the next has started', async ($, on) => {
  const lab = stand($, on, { messages: 20_000 })
  await lab.start('t1', 'first')
  await lab.step('t1', 0)
  await lab.complete('t1')
  await ($.session as Any).measure({ changed: ['context'] }) // queued, not yet run
  await lab.start('t2', 'second')
  await lab.measured(['cost']) // a cost tick counts nothing
  expect(lab.world.counts.filter(one => one === 'full')).toHaveLength(1)
  const ui = await lab.open()
  await ui.press({ key: 'scrub-older' })
  expect(await screen(ui)).toMatch(/past · \d\d:\d\d · first/)
  await ui.unmount()
})

test('a turn still running is labelled so, and its end replaces its window', async ($, on) => {
  const lab = stand($, on, { messages: 20_000 })
  await lab.start('t1', 'work')
  await lab.step('t1', 0)
  await lab.measured(['context', 'rateLimits'])
  const ui = await lab.open()
  await ui.press({ key: 'scrub-older' })
  expect(await screen(ui)).toMatch(/past · running · \d\d:\d\d · work/)
  lab.world.messages = 30_000
  await lab.end('t1')
  const all = await screen(ui)
  expect(all).toMatch(/past · \d\d:\d\d · work/)
  expect(all).toContain('33.0k / 200.0k')
  await ui.unmount()
})

test('a compaction seals finished turns and leaves the running one open', async ($, on) => {
  const lab = stand($, on)
  await turn(lab, 't1', 60_000)
  lab.world.messages = 5_000
  await lab.compact()
  await lab.measured()
  const ui = await lab.open()
  await ui.press({ key: 'scrub-older' })
  expect(await screen(ui)).toContain('63.0k / 200.0k')
  await ui.press({ key: 'scrub-live' })
  await lab.start('t2', 'long one')
  await lab.step('t2', 0)
  await lab.measured()
  lab.world.messages = 2_000
  await lab.compact({ trigger: 'auto' })
  lab.world.messages = 9_000
  await lab.end('t2')
  await ui.press({ key: 'scrub-older' })
  expect(await screen(ui)).toContain('12.0k / 200.0k')
  await ui.unmount()
})

test('a count still waiting when a compaction starts is filed, then sealed', async ($, on) => {
  const lab = stand($, on)
  await lab.run('xrm')
  await lab.start('t1', 'before it')
  await lab.step('t1', 0)
  await lab.complete('t1')
  let isCounted = false
  lab.world.usage = () => { const tokens = isCounted ? 2_000 : 60_000; isCounted = true; return breakdown([used('Messages', tokens)]) }
  await ($.session as Any).measure({ changed: ['context'] }) // queued, not run
  await lab.compact()
  await lab.measured() // the engine's own count of the compacted window
  const ui = await lab.open()
  await ui.press({ key: 'scrub-older' })
  expect((await texts(ui))[0]).toContain('60.0k / 200.0k')
  await ui.unmount()
})

// Nothing the pane draws as one row may run past it: a wrapped row would move
// every viewport away from where the wheel looks for it.
for (const surface of ['terminal', 'mobile', 'vscode']) {
  for (const columns of [24, 35]) {
    test(`on ${surface} at ${columns} columns every row keeps to one`, async ($, on) => {
      const lab = stand($, on, { files: { [RULES]: 'a rule that is rather longer than the pane is wide\n'.repeat(20) } })
      lab.world.usage = deferredToo(lab)
      for (let index = 0; index < 8; index += 1) await lab.step('sub', index, { agentId: `agent-${index}` })
      await lab.start('t1', 'a prompt long enough to run past a narrow pane')
      await lab.prompt('words')
      await lab.step('t1', 0)
      await lab.call('b', 'Bash', { command: 'x'.repeat(80) }, 'y'.repeat(80))
      await lab.end('t1')
      const ui = await lab.open(surface, columns)
      const tooWide = async () => (await texts(ui)).filter(text => text.trim() !== 'Shifts' && !text.startsWith('sum ')).filter(text => text.length > columns)
      await press(ui, 'memory')
      await press(ui, `memory/${RULES}`)
      expect(await tooWide()).toEqual([])
      await ui.press({ key: 'scrub-older' })
      expect((await tooWide()).filter(text => !text.startsWith('past · '))).toEqual([]) // that one is the hover box's
      await ui.press({ key: 'scrub-live' })
      await ui.press({ key: 'tab-turns' })
      await press(ui, 'turn/t1')
      await press(ui, 'turn/t1/0')
      expect(await tooWide()).toEqual([])
      await ui.press({ key: 'tab-messages' })
      expect(await tooWide()).toEqual([])
      if (surface !== 'terminal') for (const label of await labels(ui)) expect(label.length).toBeLessThanOrEqual(columns)
      await ui.unmount()
    })
  }
}

test('an open turn has a button to its window, once it has one', async ($, on) => {
  const lab = stand($, on)
  await lab.start('t0', 'no count')
  await lab.complete('t0')
  await turn(lab, 't1', 60_000, 'counted')
  const ui = await lab.open()
  await ui.press({ key: 'tab-turns' })
  await press(ui, 'turn/t0')
  expect(await labels(ui)).not.toContain('window at this turn')
  await press(ui, 'turn/t1')
  await ui.press({ key: 'turn/t1/window' })
  expect(await screen(ui)).toMatch(/past · \d\d:\d\d · counted/)
  await ui.unmount()
})
