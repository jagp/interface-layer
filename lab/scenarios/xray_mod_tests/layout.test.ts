// How a document becomes rows, and how a viewport or a block of lines moves over them.
import { expect } from 'claude-code/testing'
import { bodyRows, cachedViewport, forgetViewport, laidOut, nextState, sliceProps } from './viewport-host'
import { documentText, frameFoot, framed, framedWidth, layout, rowText, withinBudget, wrap } from './viewport-layout'
import { apply, clampOffset, dragTarget, FOLLOWING, INITIAL, isOverViewport, keyToIntent, keyToPan, shownOffset, titleBar } from './viewport-model'
import { hoverAfter, LINES_BUDGET, maxColumnOf, pointerStep, revealBox, revealOf, shownText, withinLinesBudget } from './lines-model'
import { test } from './lab.kit'

type Any = any
const doc = (mode: string, body: string, heading?: string): Any => ({ title: 'd', sections: [{ mode, body, ...(heading ? { heading } : {}) }] })
const rowsOf = (mode: string, body: string, width = 40) => layout(doc(mode, body), width).rows

test('long lines wrap by words and lose nothing', () => {
  expect(wrap('one two three', 7)).toEqual(['one two', 'three'])
  expect(wrap('', 10)).toEqual([''])
  expect(wrap('abcdefghij', 4)).toEqual(['abcd', 'efgh', 'ij'])
  expect(wrap('• one two three', 9, '  ')).toEqual(['• one two', '  three'])
  const long = 'The quick brown fox jumps over an extraordinarily-long-hyphenated-word and rests'
  for (const width of [5, 11, 17, 30]) {
    const rows = wrap(long, width)
    expect(Math.max(...rows.map(row => row.length))).toBeLessThanOrEqual(width)
    expect(rows.join('').replace(/\s/g, '')).toBe(long.replace(/\s/g, ''))
  }
})

test('code is numbered and cut, keeping its whole line to pan along', () => {
  const laid = layout(doc('code', Array.from({ length: 12 }, (_, index) => `line ${index} ${'x'.repeat(30)}`).join('\n')), 20)
  expect([laid.gutterWidth, laid.textWidth]).toEqual([2, 15])
  expect(laid.rows).toHaveLength(12)
  expect(laid.rows[0]).toMatchObject({ gutter: '1', text: 'line 0 xxxxxxxx', full: `line 0 ${'x'.repeat(30)}` })
  expect(rowText(laid.rows[0]!, 2)).toBe(' 1 │ line 0 xxxxxxxx')
  expect(rowText({ gutter: '', text: 'plain' }, 0)).toBe('plain')
})

test('Windows line ends and tabs leave no trace', () => {
  for (const mode of ['text', 'code', 'markdown']) {
    expect(rowsOf(mode, 'a\r\n\tb\r\nc').map(row => row.text)).toEqual(['a', '  b', 'c'])
  }
})

test('markdown is lightly styled; fences carry on until closed', () => {
  const rows = rowsOf('markdown', '# Title\ntext\n- item\n  * inner\n> said\n```ts\n# not a title\n```\n## After')
  expect(rows.map(row => [row.text, row.style])).toEqual([['Title', 'heading'], ['text', undefined], ['• item', undefined], ['  • inner', undefined], ['> said', 'dim'], ['```ts', 'dim'], ['# not a title', 'dim'], ['```', 'dim'], ['After', 'heading']])
  expect(rowsOf('markdown', `\`\`\`\n${'y'.repeat(60)}\n\`\`\``)[1]).toMatchObject({ text: 'y'.repeat(40), full: 'y'.repeat(60) })
  expect(rowsOf('markdown', '- one two three', 9).map(row => row.text)).toEqual(['• one two', '  three'])
})

test('an empty body says so, and an unmeasured pane gets a sane width', () => {
  expect(layout({ title: 't', sections: [{ heading: 'h', mode: 'text', body: ' \n' }] }, 40).rows).toEqual([{ gutter: '', text: 'h', style: 'heading' }, { gutter: '', text: '(empty)', style: 'dim' }])
  expect(layout(doc('text', 'x'), 0).textWidth).toBe(80)
})

test('copied text is as written', () => {
  expect(documentText({ title: 't', sections: [{ heading: 'h', mode: 'code', body: '\ta\n' + 'b'.repeat(200) }, { mode: 'text', body: 'end' }] })).toBe(`h\n\ta\n${'b'.repeat(200)}\n\nend`)
})

test('the frame takes its room out of the text\'s', () => {
  expect([framedWidth(100), framedWidth(60, 0), framedWidth(0), framedWidth(2)]).toEqual([96, 58, 0, 1])
  expect(framed('x')).toBe('│ x')
  expect(frameFoot(5)).toBe('└────')
})

test('a page stops at its row or character budget', () => {
  const rows = Array.from({ length: 10 }, () => ({ gutter: '', text: 'abcde' }))
  expect(withinBudget(rows, 0, { chars: 1_000, rows: 4, rowCost: 5 })).toHaveLength(4)
  expect(withinBudget(rows, 0, { chars: 35, rows: 100, rowCost: 5 })).toHaveLength(3)
  expect(withinBudget(rows, 2, { chars: 30, rows: 100, rowCost: 5 })).toHaveLength(2) // the gutter weighs too
})

test('scrolling stays inside the text', () => {
  expect([clampOffset(-3, 30, 12), clampOffset(99, 30, 12), clampOffset(5, 8, 12)]).toEqual([0, 18, 0])
  expect(apply(INITIAL, { type: 'scroll', by: 99 }, 30, 12)).toEqual({ offset: 18, collapsed: false })
  expect(apply({ offset: 25, collapsed: false }, { type: 'scroll', by: -1 }, 30, 12).offset).toBe(17) // from where it stands
  expect(apply(INITIAL, { type: 'toggle' }, 30, 12).collapsed).toBe(true)
  expect(apply(INITIAL, { type: 'pan', to: 50 }, 30, 12, 20).column).toBe(20)
  expect(apply(INITIAL, { type: 'pan', to: 50 }, 30, 12).column).toBe(0)
})

test('a following view keeps to the end, lets go when scrolled up, and follows again at the end', () => {
  expect(shownOffset(FOLLOWING, 50, 20)).toBe(30)
  const up = apply(FOLLOWING, { type: 'scroll', by: -5 }, 50, 20)
  expect(up).toMatchObject({ offset: 25, follow: false })
  expect(shownOffset(up, 80, 20)).toBe(25)
  expect(apply(up, { type: 'scroll', by: 5 }, 50, 20).follow).toBe(true)
  expect(apply(INITIAL, { type: 'scroll', by: 99 }, 50, 20).follow).toBeUndefined()
})

test('keys move as documented', () => {
  const by = (key: string) => keyToIntent(key, 12, 300, 10)
  expect(['up', 'down', 'pageup', 'pagedown', 'home', 'end'].map(by)).toEqual([-1, 1, -12, 12, -300, 300].map(step => ({ type: 'scroll', by: step })))
  expect(by('left')).toEqual({ type: 'pan', to: 2 })
  expect(by('right')).toEqual({ type: 'pan', to: 18 })
  expect(by('q')).toBeNull()
  expect(keyToPan('up', 0)).toBeNull()
  expect(dragTarget({ x: 20, column: 4 }, 15)).toBe(9)
})

test('the wheel finds a viewport by the pane\'s own offset, first row in, last row out', () => {
  expect([4, 5, 16, 17].map(row => isOverViewport(0, row, 5, 12))).toEqual([false, true, true, false])
  expect([isOverViewport(5, 0, 5, 12), isOverViewport(5, 12, 5, 12)]).toEqual([true, false])
})

test('the title row keeps its controls at every width, and clicks land on them', () => {
  for (const columns of [17, 21, 28, 40, 100]) {
    const bar = titleBar('a rather long document title', 0, 12, 500, false, columns)
    expect(bar.text.length).toBeLessThanOrEqual(columns)
    expect(bar.text.endsWith('[open] [copy]')).toBe(true)
    expect(bar.hits.map(hit => hit.intent.type)).toEqual(['toggle', 'popout', 'copy'])
    expect(bar.hits.slice(1).map(hit => bar.text.slice(hit.from, hit.to))).toEqual(['[open]', '[copy]'])
  }
  expect(titleBar('demo', 12, 12, 540, false).text).toBe('▾ demo  13–24/540  [open] [copy]')
  expect(titleBar('demo', 0, 0, 0, true).text).toBe('▸ demo  empty  [open] [copy]')
  expect(titleBar('a rather long document title', 0, 12, 500, false, 30).text).not.toContain('/500') // the range goes before the title does
})

test('a document is laid out once per id and size, shared by draws at the same time', async () => {
  let builds = 0
  const build = async () => ((builds += 1), await Promise.resolve(), doc('text', 'one\ntwo'))
  const [first, second] = await Promise.all([laidOut('k', 'a', 40, 6, build), laidOut('k', 'a', 40, 6, build)])
  expect(first).toBe(second)
  await laidOut('k', 'a', 40, 6, build)
  expect(builds).toBe(1)
  for (const [id, width, height] of [['b', 40, 6], ['b', 30, 6], ['b', 30, 5]] as const) await laidOut('k', id, width, height, build)
  expect(builds).toBe(4)
  expect(cachedViewport('k')).toMatchObject({ id: 'b', lineCount: 2, text: 'one\ntwo' })
  expect(bodyRows('k')).toBe(2)
  expect(bodyRows('never')).toBe(0)
})

test('a document forgotten while it was being read is not kept', async () => {
  let finish = (_: Any) => {}
  const slow = laidOut('late', 'a', 40, 6, () => new Promise(done => { finish = done }))
  forgetViewport('late')
  finish(doc('text', 'stale'))
  await slow
  expect(cachedViewport('late')).toBeUndefined()
  await laidOut('late', 'a', 40, 6, () => doc('text', 'fresh'))
  expect(cachedViewport('late')?.text).toBe('fresh')
})

test('a failed read does not stick', async () => {
  await laidOut('bad', 'a', 40, 6, () => Promise.reject(new Error('no'))).catch(() => undefined)
  expect((await laidOut('bad', 'a', 40, 6, () => doc('text', 'ok'))).text).toBe('ok')
})

test('a viewport hands over only its slice, panned together and clamped', async () => {
  const entry = await laidOut('s', 'a', 24, 5, () => doc('code', Array.from({ length: 30 }, (_, index) => `${index} ${'abcdefghij'.repeat(index === 3 ? 4 : 1)}`).join('\n')))
  const { textWidth } = entry.layout
  const props = sliceProps(entry, { offset: 2, collapsed: false, column: 5 })
  expect(props).toMatchObject({ startLine: 2, total: 30, height: 5, column: 5, maxColumn: 42 - textWidth })
  expect(props.rows.map(row => row.text.slice(0, 4))).toEqual(['defg', 'defg', 'defg', 'defg', 'defg'])
  expect(props.rows.some(row => 'full' in row)).toBe(false)
  expect(sliceProps(entry, { offset: 999, collapsed: false, column: 999 })).toMatchObject({ startLine: 25, column: 42 - textWidth })
  expect(nextState(entry, INITIAL, { type: 'pan', to: 999 }).column).toBe(42 - textWidth)
  expect(nextState(entry, INITIAL, { type: 'scroll', by: 999 }).offset).toBe(25)
  // wrapped text never pans
  const text = await laidOut('s2', 'a', 24, 5, () => doc('text', 'word '.repeat(40)))
  expect(sliceProps(text, { offset: 0, collapsed: false, column: 9 })).toMatchObject({ column: 0, maxColumn: 0 })
})

const lines: Any = { rows: [{ text: 'a'.repeat(50), press: 'one' }, { text: 'plain' }], column: 0, maxColumn: 20, divider: 24 }
const down = (x: number, props = lines) => pointerStep(null, { type: 'down', x, y: 0 }, props).gesture as Any

test('a click presses the line under it; a drag never does', () => {
  expect(pointerStep(down(3), { type: 'up', x: 3, y: 0 }, lines)).toEqual({ gesture: null, post: { type: 'press', press: 'one' } })
  expect(pointerStep(down(3), { type: 'up', x: 3, y: 1 }, lines).post).toBeUndefined()
  const dragged = pointerStep(down(10), { type: 'move', x: 4, y: 0, button: 'left' }, lines) as Any
  expect(dragged.post).toEqual({ type: 'pan', to: 6 })
  expect(pointerStep(dragged.gesture, { type: 'up', x: 4, y: 0 }, lines).post).toBeUndefined()
  expect((pointerStep(down(10), { type: 'move', x: -900, y: 0, button: 'left' }, lines) as Any).post.to).toBe(20)
  expect(pointerStep(down(10), { type: 'move', x: 60, y: 0, button: 'left' }, lines)).toEqual({}) // already at the edge
  expect(pointerStep(down(10), { type: 'move', x: 4, y: 0 }, lines)).toEqual({}) // no button held
})

test('the divider resizes, found through the pan, and a click on it goes back to auto', () => {
  const resized = pointerStep(down(24), { type: 'move', x: 30, y: 0, button: 'left' }, lines) as Any
  expect(resized.post).toEqual({ type: 'width', to: 30 })
  expect((pointerStep(down(24), { type: 'move', x: 500, y: 0, button: 'left' }, lines) as Any).post.to).toBe(60)
  expect((pointerStep(down(24), { type: 'move', x: -500, y: 0, button: 'left' }, lines) as Any).post.to).toBe(8)
  expect(pointerStep(down(24), { type: 'up', x: 24, y: 0 }, lines).post).toEqual({ type: 'width', to: null })
  const panned = { ...lines, column: 4 }
  expect((pointerStep(down(20, panned), { type: 'move', x: 22, y: 0, button: 'left' }, panned) as Any).post).toEqual({ type: 'width', to: 26 })
  expect((pointerStep(down(24, panned), { type: 'move', x: 22, y: 0, button: 'left' }, panned) as Any).post.type).toBe('pan')
})

test('lines are cut from the panned column; the reach is the longest overhang', () => {
  expect(shownText({ text: 'abcdefgh' }, 2, 3)).toBe('cde')
  expect(maxColumnOf([{ text: 'a'.repeat(50) }, { text: 'b' }], 35)).toBe(15)
  expect(maxColumnOf([{ text: 'b' }], 35)).toBe(0)
})

test('the size budget keeps the top and counts the rest, reveals and Buttons weighed in', () => {
  const many = (count: number, more: Any = {}) => Array.from({ length: count }, (_, index) => ({ text: 'x'.repeat(52), press: `${index}`.padStart(10), ...more }))
  expect(LINES_BUDGET).toBeLessThan(90_000)
  expect(withinLinesBudget(many(5), 1_000)).toHaveLength(5)
  const cut = withinLinesBudget(many(20), 1_100) // 110 a line: ten fit
  expect(cut).toHaveLength(11)
  expect(cut.at(-1)).toMatchObject({ dim: true })
  expect(cut.at(-1)?.text).toContain('10 more lines not drawn')
  expect(withinLinesBudget(many(11), 1_100).at(-1)?.text).toContain('1 more line not')
  expect(withinLinesBudget(many(20, { reveal: 'r'.repeat(110) }), 1_100)).toHaveLength(6)
  expect(withinLinesBudget(many(20, { reveal: 'r'.repeat(110) }), 2_420, false)).toHaveLength(11) // a Button line: 242, no reveal
})

test('hovering reveals only what is hidden', () => {
  expect(hoverAfter(undefined, { type: 'move', y: 3 })).toBe(3)
  expect(hoverAfter(3, { type: 'move', y: 4, button: 'left' })).toBe(3)
  expect(hoverAfter(3, { type: 'leave', y: 3 })).toBeUndefined()
  expect(hoverAfter(3, { type: 'down', y: 3 })).toBeUndefined()
  expect(revealOf({ text: 'short' }, 0, 20)).toBeUndefined()
  expect(revealOf({ text: 'short   ' }, 0, 6)).toBeUndefined()
  expect(revealOf({ text: 'longer than that' }, 0, 6)).toBe('longer than that')
  expect(revealOf({ text: 'short' }, 2, 20)).toBe('short')
  expect(revealOf({ text: 'cut na', reveal: 'cut name' }, 0, 20)).toBe('cut name')
  expect(revealOf(undefined, 0, 20)).toBeUndefined()
})

test('the reveal box sits under its row, else above, and stays inside its block', () => {
  expect(revealBox('abcdefgh', 0, 10, 10)).toEqual({ top: 1, lines: ['abcdefgh'] })
  expect(revealBox('abcdefghij', 2, 10, 10)).toEqual({ top: 3, lines: ['abcdefgh', 'ij'] })
  expect(revealBox('abcdefgh', 9, 10, 10)?.top).toBe(6)
  expect(revealBox('x'.repeat(100), 1, 4, 10)).toEqual({ top: 0, lines: ['xxxxxxxx', 'xxxxxxx…'] })
  expect(revealBox('abc', 0, 2, 10)).toBeUndefined()
  expect(revealBox('abc', 0, 10, 5)).toBeUndefined()
})
