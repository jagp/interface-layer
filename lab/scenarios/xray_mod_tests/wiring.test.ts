// The small rules (labels, caps, cuts, folds) seen where a person meets them: on the
// screen and in the commands. A rule that works on its own but is no longer asked
// for passes the tests of the rule; it fails here.
import { expect } from 'claude-code/testing'
import { body, breakdown, labels, lineTexts, lineWith, POPOUT, press, screen, settle, stand, test, texts, used, viewport } from './lab.kit'

type Any = any
const MARKED = '<command-message>review is running</command-message>\n<command-name>/review</command-name>\n<command-args>12</command-args>'
const PROMPTS: [string, string, string][] = [
  ['a slash command', MARKED, '/review'],
  ['markup and line breaks', '  look at\n\n<b>this</b>\tplease ', 'look at this please'],
  ['a very long prompt', 'w'.repeat(300), 'w'.repeat(60)],
  ['no prompt at all', '', '(continuation)'],
]
for (const [name, prompt, label] of PROMPTS) {
  test(`a turn started by ${name} reads the same in the tab, the command and the scrub bar`, async ($, on) => {
    const lab = stand($, on)
    await lab.start('t1', prompt)
    await lab.step('t1', 0)
    await lab.end('t1')
    expect((await lab.run('xray-mod-turns')).split('\n')[0]).toBe(`▸ 1.0s · answer · ${label}`)
    for (const surface of ['terminal', 'mobile']) {
      const ui = await lab.open(surface, 120)
      await ui.press({ key: 'tab-turns' })
      expect((await screen(ui)).split('\n')).toContain(`▸ 1.0s · answer · ${label}`)
      await ui.press({ key: 'tab-window' })
      await ui.press({ key: 'scrub-older' })
      expect((await texts(ui)).find(text => text.startsWith('past · '))).toMatch(/^past · \d\d:\d\d · /)
      expect((await texts(ui)).find(text => text.startsWith('past · '))!.endsWith(` · ${label}`)).toBe(true)
      await ui.press({ key: 'scrub-live' })
      await ui.unmount()
    }
  })
}

for (const surface of ['mobile', 'vscode']) {
  test(`on ${surface} the sum line wraps whole, its notes included, in a pane too narrow for it`, async ($, on) => {
    const lab = stand($, on, { messages: 1_000 })
    await lab.call('b', 'Bash', {}, 'x'.repeat(7_998))
    await lab.start('t1')
    await lab.step('t1', 0)
    await lab.step('t1', 1) // a quick count only: the statics are estimates
    await settle()
    for (const columns of [20, 40]) {
      const ui = await lab.mount(surface, columns)
      const sum = (await ui.findAll({ type: 'Text' })).find((one: Any) => (one.text ?? '').startsWith('sum '))
      expect(sum.text).toBe("sum 4.0k of 4.0k used · active ≈ chars÷4, scaled ×0.50 to fit Messages · static ≈ est. until the turn's full count")
      expect(sum.props.maxLines).toBeUndefined()
      expect(String(sum.props.wrap ?? 'wrap')).not.toContain('truncate')
      await ui.unmount()
    }
  })
}

test('the ledger, its tab and its windows keep the last twenty turns', async ($, on) => {
  const lab = stand($, on)
  for (let index = 0; index < 22; index += 1) {
    await lab.start(`t${index}`, `prompt ${index}`)
    await lab.step(`t${index}`, 0)
    await lab.end(`t${index}`)
  }
  const ui = await lab.open()
  expect(await labels(ui)).toContain('Turns (20)')
  let steps = 0
  while ((await labels(ui)).includes('◂ older')) { await ui.press({ key: 'scrub-older' }); steps += 1 }
  expect(steps).toBe(20)
  expect(await screen(ui)).toContain('prompt 2')
  await ui.press({ key: 'tab-turns' })
  const turns = (await lineTexts(ui)).filter(text => text.startsWith('▸'))
  expect([turns.length, turns[0]!.split(' ').at(-1), turns.at(-1)!.split(' ').at(-1)]).toEqual([20, '21', '2'])
  await ui.unmount()
})

test('a past window folds a long group; the live one lists it whole', async ($, on) => {
  const names = Array.from({ length: 25 }, (_, index) => ({ name: `skill-${index}`, tokens: 100 - index }))
  const lab = stand($, on, { extra: { skills: { skillFrontmatter: names } } })
  await lab.start('t1')
  await lab.step('t1', 0)
  await lab.end('t1')
  const ui = await lab.open()
  await press(ui, 'skill')
  expect(await lineWith(ui, 'skill-24')).toBeDefined()
  await ui.press({ key: 'scrub-older' })
  expect(await lineWith(ui, 'skill-19')).toBeDefined()
  expect(await lineWith(ui, 'skill-20')).toBeUndefined()
  expect((await lineWith(ui, '… 5 more')).text).toContain(String(80 + 79 + 78 + 77 + 76))
  expect(await screen(ui)).toContain('sum 53.0k of 53.0k used')
  await ui.unmount()
})

test('files read as markdown, other texts as written', async ($, on) => {
  const text = '# Title\n- item\n'
  const lab = stand($, on, { extra: { memoryFiles: [{ path: '/m/a.md', tokens: 5 }, { path: '/m/b.txt', tokens: 4 }] }, files: { '/m/a.md': text, '/m/b.txt': text } })
  const ui = await lab.open()
  await press(ui, 'memory')
  await press(ui, 'memory//m/a.md')
  expect((await viewport(ui, 'item')).rows.slice(0, 2)).toMatchObject([{ text: 'Title', style: 'heading' }, { text: '• item' }])
  await press(ui, 'memory//m/b.txt')
  expect((await body(ui, 'item')).startsWith('# Title\n- item')).toBe(true)
  await ui.unmount()
})

test('busy rows show their newest and count the rest', async ($, on) => {
  const lab = stand($, on)
  for (let index = 1; index <= 23; index += 1) {
    await lab.call(`b${index}`, 'Bash', {}, `out ${index}`)
    await lab.say(`said ${index}`)
  }
  const ui = await lab.open()
  await press(ui, 'tool')
  await press(ui, 'tool/Bash')
  expect((await body(ui, 'item')).split('\n')[0]).toBe('call 23 · input')
  await ui.key({ key: 'end', in: 'item' })
  expect(await body(ui, 'item')).toContain('3 older calls not shown.')
  await press(ui, 'conversation')
  await press(ui, 'conversation/assistant text')
  expect((await body(ui, 'item')).split('\n').slice(0, 2)).toEqual(['20', 'said 23'])
  await ui.key({ key: 'end', in: 'item' })
  expect(await body(ui, 'item')).toContain('said 4')
  expect(await body(ui, 'item')).not.toContain('said 3\n')
  await ui.unmount()
})

test('a very long message is kept cut, and says so', async ($, on) => {
  const lab = stand($, on)
  await lab.prompt('z'.repeat(9_000))
  const ui = await lab.open()
  await press(ui, 'conversation')
  await press(ui, 'conversation/prompt')
  await ui.key({ key: 'end', in: 'item' })
  expect(await body(ui, 'item')).toContain('(cut at 8000 characters)')
  await ui.unmount()
})

test('a failed call is headed as an error', async ($, on) => {
  const lab = stand($, on)
  await lab.ask('b', 'Bash', {}, 'boom')
  lab.world.rows = lab.world.rows.map(row => ({ ...row, toolUses: row.toolUses.map((use: Any) => ({ ...use, isError: true })) }))
  const ui = await lab.open()
  await press(ui, 'tool')
  await press(ui, 'tool/Bash')
  expect(await body(ui, 'item')).toContain('call 1 · error')
  await ui.press({ key: 'tab-messages' })
  expect(await body(ui, 'messages')).toContain('Bash · error')
  await ui.unmount()
})

test('the newest skill listing is the one shown', async ($, on) => {
  const lab = stand($, on, { extra: { skills: { skillFrontmatter: [{ name: 'commit', tokens: 9 }] } } })
  await lab.attach('skill_listing', '- commit: old words')
  await lab.attach('skill_listing', '- commit: new words')
  const ui = await lab.open()
  await press(ui, 'skill')
  await press(ui, 'skill/commit')
  expect(await body(ui, 'item')).toContain('new words')
  expect(await body(ui, 'item')).not.toContain('old words')
  await ui.unmount()
})

test('each source of text lands on its own row of the table', async ($, on) => {
  const lab = stand($, on, { extra: { mcpTools: [{ name: 'mcp__claude_ai_Mail__send', serverName: 'claude.ai Mail', tokens: 10, isLoaded: true }] } })
  await lab.call('a', 'Agent', { subagent_type: 'reviewer' }, 'r'.repeat(400))
  await lab.call('m', 'mcp__claude_ai_Mail__send', {}, 'm'.repeat(800))
  await lab.attach('todo_reminder', 'i'.repeat(1_200))
  await lab.store({ door: 'response', origin: { kind: 'model', model: 'm' }, message: { type: 'assistant', role: 'assistant', content: [{ type: 'thinking', thinking: 't'.repeat(1_600) }] } })
  const rows = (await lab.run('xray-mod-attribution')).split('\n').map(line => line.trim().replace(/\s+/g, ' '))
  expect(rows).toEqual(expect.arrayContaining(['· reviewer — 107 ×1', '· claude.ai Mail 10 201 ×1', '· todo_reminder — 300', '· assistant text — 400']))
})

test('a second open of the pane keeps the log to its last twelve', async ($, on) => {
  const lab = stand($, on, { usage: () => breakdown([used('Messages', 1_000)]) })
  for (let index = 0; index < 15; index += 1) await lab.step('sub', index, { agentId: `a${index}` })
  const ui = await lab.open()
  expect((await viewport(ui, 'shifts')).total).toBe(12)
  await ui.unmount()
})

test('the turn on screen shows short numbers, and marks the step that is open', async ($, on) => {
  const lab = stand($, on, { stepAnswer: { usage: { input_tokens: 1_500, cache_creation_input_tokens: 0, cache_read_input_tokens: 40_000, output_tokens: 90, model: 'm' } } })
  await lab.start('t1')
  await lab.prompt('go')
  await lab.step('t1', 0)
  await lab.say('done')
  await lab.complete('t1')
  const ui = await lab.open()
  await ui.press({ key: 'tab-turns' })
  await press(ui, 'turn/t1')
  expect((await lineWith(ui, 'total')).text.trim().split(/\s+/)).toEqual(['total', '1.5k', '0', '40.0k', '90'])
  const step = async () => (await lineTexts(ui)).find(text => / 40\.0k .*\+/.test(text))!
  expect((await step()).startsWith('▸ 0')).toBe(true)
  await press(ui, 'turn/t1/0')
  expect((await step()).startsWith('▾ 0')).toBe(true)
  await ui.unmount()
})

test('a past window keeps what each source had added by then', async ($, on) => {
  const lab = stand($, on)
  await lab.start('t1')
  await lab.step('t1', 0)
  await lab.call('b', 'Bash', {}, 'x'.repeat(7_998))
  await lab.end('t1')
  await lab.call('c', 'Bash', {}, 'x'.repeat(7_998))
  const ui = await lab.open()
  expect((await lineWith(ui, 'Built-in tools')).text).toMatch(/4\.0k ×2$/)
  await ui.press({ key: 'scrub-older' })
  expect((await lineWith(ui, 'Built-in tools')).text).toMatch(/2\.0k ×1$/)
  await ui.unmount()
})

test('headings stand out and quoted code steps back, in the viewport and the table', async ($, on) => {
  const lab = stand($, on, { extra: { memoryFiles: [{ path: '/m/a.md', tokens: 5 }] }, files: { '/m/a.md': '# Title\n> quoted\nplain' } })
  const ui = await lab.open()
  await press(ui, 'memory')
  await press(ui, 'memory//m/a.md')
  const styles = async (key: string) => (((await ui.drawn({ in: key })) as Any).children as Any[]).map(one => [String(one.children?.[0] ?? '').trim(), Boolean(one.props?.bold), Boolean(one.props?.dimColor)])
  expect((await styles('item')).slice(1, 4)).toEqual([['│ Title', true, false], ['│ > quoted', false, true], ['│ plain', false, false]])
  const head = (await styles('lines/table/0'))[0]!
  expect([head[0].startsWith('tokens'), head[1]]).toEqual([true, true])
  await ui.unmount()
})

test('a pop-out\'s title leaves room for its controls, and its link names the file briefly', async ($, on) => {
  const path = `/m/${'folder'.repeat(8)}/${'name'.repeat(8)}.md`
  const lab = stand($, on, { extra: { memoryFiles: [{ path, tokens: 5 }] }, files: { [path]: 'x' } })
  const ui = await lab.open()
  await press(ui, 'memory')
  await press(ui, `memory/${path}`)
  expect((await ui.findAll({ type: 'Link' }))[0].props.label).toBe(`…${path.slice(2)}`)
  await ui.unmount()
  const phone = await lab.mount('mobile')
  await phone.press({ key: 'item/open' })
  const pop = await lab.mount('terminal', 50, 0, POPOUT)
  expect((await texts(pop))[0]!.length + '[ close ] [ copy ] '.length).toBeLessThanOrEqual(50)
  expect((await texts(pop))[0]!.endsWith('…')).toBe(true)
  await pop.unmount()
  await phone.unmount()
})

test('the demo says when its pane is not drawn', async ($, on) => {
  const lab = stand($, on, { placed: { isPlaced: false, reason: 'no surface' } })
  expect(await lab.run('xray-mod-viewport-demo')).toBe('Open but not drawn: no surface')
})
