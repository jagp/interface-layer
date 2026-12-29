// Viewport controls, the pop-out pane, and the page shown when a pop-out opens behind.
import { expect } from 'claude-code/testing'
import { body, CONTEXT, drawnIn, labels, POPOUT, press, range, screen, stand, test, texts, viewport } from './lab.kit'

type Any = any
const FILE = '/home/me/rules/CLAUDE.md'
const openFile = async ($: Any, on: Any, text: string, surface = 'terminal', columns = 100) => {
  const lab = stand($, on, { extra: { memoryFiles: [{ path: FILE, tokens: 5 }] }, files: { [FILE]: text } })
  const ui = await lab.open(surface, columns)
  await press(ui, 'memory')
  await press(ui, `memory/${FILE}`)
  return { lab, ui }
}
// Click a control on the open item's title row.
const click = async (ui: Any, control: string) => {
  const [title] = await drawnIn(ui, 'item')
  await ui.pointer({ type: 'down', x: control === 'marker' ? 0 : title!.indexOf(control) + 1, y: 0, button: 'left', in: 'item' })
  await ui.drawn()
}
const thirty = Array.from({ length: 30 }, (_, index) => `rule ${index + 1}`).join('\n')

test('keys, marker and copy work on an open viewport', async ($, on) => {
  const { lab, ui } = await openFile($, on, thirty)
  const rows = await drawnIn(ui, 'item')
  expect(rows).toHaveLength(14)
  expect(rows.slice(1, 13)).toEqual(Array.from({ length: 12 }, (_, index) => `│ rule ${index + 1}`))
  expect(rows[13]).toMatch(/^└─+$/)
  for (const [key, shown] of [['down', '2-13'], ['pagedown', '14-25'], ['end', '19-30'], ['up', '18-29'], ['pageup', '6-17'], ['home', '1-12']] as const) {
    await ui.key({ key, in: 'item' })
    expect(await range(ui, 'item')).toBe(`${shown}/30`)
  }
  await click(ui, '[copy]')
  expect(lab.world.copies).toEqual([thirty])
  expect(lab.world.toasts).toEqual(['Copied 30 lines'])
  lab.world.copyAnswer = { isCopied: false, reason: 'no clipboard' }
  await click(ui, '[copy]')
  expect(lab.world.toasts.at(-1)).toBe('Copy failed: no clipboard')
  await click(ui, 'marker')
  expect(await drawnIn(ui, 'item')).toHaveLength(1)
  expect((await drawnIn(ui, 'item'))[0]!.startsWith('▸ ')).toBe(true)
  await click(ui, 'marker')
  expect(await drawnIn(ui, 'item')).toHaveLength(14)
  await ui.unmount()
})

test('no row of a viewport loses its end to the frame', async ($, on) => {
  const { ui } = await openFile($, on, 'word '.repeat(200), 'terminal', 50)
  await ui.resize({ columns: 48, rows: 14, in: 'item' })
  const drawn = (await drawnIn(ui, 'item')).slice(1, -1).map(row => row.slice(2)).join(' ')
  expect(drawn).toMatch(/^(word ?)+$/)
  await ui.resize({ columns: 20, rows: 14, in: 'item' }) // a region narrower than the text was laid out for: still one row each
  expect((await drawnIn(ui, 'item')).every(row => row.length <= 20)).toBe(true)
  await ui.unmount()
})

test('cut lines pan by keys and drag, and stop at their ends', async ($, on) => {
  const { ui } = await openFile($, on, `\`\`\`\n${'0123456789'.repeat(12)}\n\`\`\``, 'terminal', 60)
  const line = async () => (await viewport(ui, 'item')).rows[1].text
  await ui.key({ key: 'right', in: 'item' })
  expect((await line()).startsWith('89012')).toBe(true)
  await ui.key({ key: 'left', in: 'item' })
  await ui.key({ key: 'left', in: 'item' })
  expect((await line()).startsWith('01234')).toBe(true)
  for (const [type, x, button] of [['down', 30, 'left'], ['move', 25, 'left'], ['up', 25, 'left'], ['move', 5, undefined]] as const) await ui.pointer({ type, x, y: 2, ...(button ? { button } : {}), in: 'item' })
  expect((await line()).startsWith('56789')).toBe(true)
  await ui.pointer({ type: 'down', x: 30, y: 2, button: 'left', in: 'item' })
  await ui.pointer({ type: 'move', x: 10, y: 2, in: 'item' }) // no button held: no drag
  expect((await line()).startsWith('56789')).toBe(true)
  await ui.pointer({ type: 'move', x: -900, y: 2, button: 'left', in: 'item' })
  expect((await line()).endsWith('789')).toBe(true)
  await ui.unmount()
})

test('a pop-out shows the whole document at its own width, then forgets it on close', async ($, on) => {
  const { lab, ui } = await openFile($, on, thirty + '\n' + 'long '.repeat(40))
  const before = await lab.mount('terminal', 60, 0, POPOUT)
  expect((await texts(before)).join('')).toContain('Nothing popped out')
  await before.unmount()
  await click(ui, '[open]')
  expect(lab.world.opens.at(-1)).toMatchObject({ id: POPOUT, title: '…/rules/CLAUDE.md', focus: true, closeOnEscape: true })
  expect(lab.world.toasts).toEqual([])
  expect(lab.world.closes).toEqual([])
  const pop = await lab.mount('terminal', 60, 0, POPOUT)
  const rows = await texts(pop)
  expect(rows[0]).toBe('…/rules/CLAUDE.md')
  expect(rows[1]).toBe('│ rule 1')
  expect(rows[30]).toBe('│ rule 30')
  expect(rows.at(-1)).toBe(`└${'─'.repeat(59)}`)
  expect(Math.max(...rows.map(row => row.length))).toBeLessThanOrEqual(60)
  const foot = (await pop.findAll({ type: 'Text' })).at(-1)
  expect(foot.props).toMatchObject({ wrap: 'truncate-end', maxLines: 1 })
  expect((await pop.findAll({ type: 'Text' }))[2].props).not.toHaveProperty('bold') // no empty styles: they bloat a long page
  expect(await labels(pop)).toEqual(['close', 'copy'])
  expect((await pop.findAll({ type: 'Box' })).find((box: Any) => box.children.some((child: Any) => child?.props?.label === 'close')).props.gap).toBe(1)
  await pop.press({ key: 'pop/copy' })
  expect(lab.world.copies.at(-1)).toContain('rule 30\nlong ')
  await pop.press({ key: 'pop/close' })
  expect(lab.world.closes).toEqual([POPOUT])
  await pop.unmount()
  const again = await lab.mount('terminal', 60, 0, POPOUT)
  expect((await texts(again)).join('')).toContain('Nothing popped out')
  await again.unmount()
  await ui.unmount()
})

for (const [name, line] of [['long', 'y'.repeat(94)], ['one-letter', 'z']] as const) {
  test(`a pop-out of thousands of ${name} rows stays within the engine's limit`, async ($, on) => {
    const { lab, ui } = await openFile($, on, Array.from({ length: 2_500 }, () => line).join('\n'), 'mobile')
    await ui.press({ key: 'item/open' })
    const pop = await lab.mount('terminal', 120, 0, POPOUT)
    expect((await texts(pop)).at(-1)).toMatch(/^… \d+ more rows: copy has them all\.$/)
    expect((await texts(pop)).length).toBeGreaterThan(400)
    expect(JSON.stringify(await pop.drawn()).length).toBeLessThan(100_000)
    await pop.press({ key: 'pop/copy' })
    expect(lab.world.toasts.at(-1)).toBe('Copied 2500 lines')
    await pop.unmount()
    await ui.unmount()
  })
}

test('a pop-out the surface will not place says why', async ($, on) => {
  const { lab, ui } = await openFile($, on, thirty)
  lab.world.placed = { isPlaced: false, reason: 'too narrow' }
  await click(ui, '[open]')
  expect(lab.world.toasts).toEqual(['Pop-out not drawn: too narrow'])
  await ui.unmount()
})

const behind = [{ id: POPOUT, isShown: false, isPlaced: true, isFocused: false, title: '' }]

test('a pop-out behind the pane becomes a page here, with a way back', async ($, on) => {
  const { lab, ui } = await openFile($, on, thirty)
  lab.world.panes = behind
  await click(ui, '[open]')
  expect(lab.world.closes).toEqual([POPOUT]) // no stray tab
  expect(await labels(ui)).toEqual(['back', 'copy'])
  const page = await texts(ui)
  expect([page[0], page[1], page[30]]).toEqual(['…/rules/CLAUDE.md', '│ rule 1', '│ rule 30'])
  expect(await lab.wheel(12, 1)).toBe(true) // plain rows: the pane scrolls itself
  await ui.press({ key: 'read/copy' })
  expect(lab.world.copies.at(-1)).toBe(thirty)
  await ui.press({ key: 'read/back' })
  expect(await labels(ui)).toContain('Window')
  expect(await body(ui, 'item')).toContain('rule 1')
  await ui.unmount()
})

test('opening the pane anew drops a page left up', async ($, on) => {
  const { lab, ui } = await openFile($, on, thirty)
  lab.world.panes = behind
  await click(ui, '[open]')
  await lab.run('xrm')
  expect(await labels(ui)).toContain('Window')
  await ui.unmount()
})

test('the demo opens under an id the engine takes, scrolls, and says where its pop-out went', async ($, on) => {
  const lab = stand($, on)
  expect(await lab.run('xray-mod-viewport-demo')).toContain('Viewport spike opened')
  const { id } = lab.world.opens[0]
  for (const one of [id, CONTEXT, POPOUT]) expect(one).toMatch(/^[A-Za-z0-9_-]{1,64}$/)
  const ui = await lab.mount('terminal', 100, 0, id)
  expect(await body(ui, 'demo')).toContain('• the wheel over it scrolls it')
  expect(await lab.wheel(4, 3, 46, id)).toBe(false)
  expect((await viewport(ui, 'demo')).startLine).toBe(3)
  expect(await lab.wheel(30, 3, 46, id)).toBe(true)
  lab.world.panes = behind
  const [title] = await drawnIn(ui, 'demo')
  await ui.pointer({ type: 'down', x: title!.indexOf('[open]'), y: 0, button: 'left', in: 'demo' })
  await ui.drawn()
  expect(lab.world.toasts).toEqual(['Opened in the "demo" tab, behind this one'])
  expect(await screen(ui)).toContain('pane filler 30')
  await ui.unmount()
})
