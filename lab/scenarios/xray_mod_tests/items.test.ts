// The rows of the Window tab that open: memory, skills, tools, servers, agents, conversation.
import { expect } from 'claude-code/testing'
import { blocks, body, holding, labels, lineWith, links, press, range, screen, stand, test, texts, viewport } from './lab.kit'

type Any = any
const FILE = '/home/me/rules/CLAUDE.md'
const memory = (tokens = 5) => ({ memoryFiles: [{ path: FILE, tokens }] })
const thirty = Array.from({ length: 30 }, (_, index) => `rule ${index + 1}`).join('\r\n')
const openRow = async (ui: Any, group: string, name: string) => { await press(ui, group); await press(ui, `${group}/${name}`) }

for (const surface of ['terminal', 'mobile']) {
  test(`on ${surface} a memory file opens under its row, framed and indented, and closes`, async ($, on) => {
    const lab = stand($, on, { extra: memory(), files: { [FILE]: thirty } })
    const ui = await lab.open(surface)
    await openRow(ui, 'memory', FILE)
    const key = surface === 'terminal' ? 'item/frame' : 'item'
    expect((await ui.findAll({ type: 'Box' })).find((box: Any) => box.key === key)?.props).toMatchObject({ marginLeft: 2, flexDirection: 'column' })
    if (surface === 'terminal') {
      expect(await viewport(ui, 'item')).toMatchObject({ title: '…/rules/CLAUDE.md', total: 30, height: 12, startLine: 0, collapsed: false })
      expect(await body(ui, 'item')).not.toContain('\r')
      expect((await lineWith(ui, 'CLAUDE.md')).text.startsWith('  ▾ ')).toBe(true)
    } else {
      const all = await texts(ui)
      const at = all.findIndex(text => text.startsWith('▾ …/rules/CLAUDE.md  1–12/30'))
      expect(all.slice(at + 1, at + 13)).toEqual(Array.from({ length: 12 }, (_, index) => `│ rule ${index + 1}`))
      expect(all[at + 13]).toBe(`└${'─'.repeat(97)}`)
      expect((await ui.findAll({ type: 'Text' }))[at + 13].props).toMatchObject({ wrap: 'truncate-end', maxLines: 1 })
      expect((await holding(ui, 'copy')).props.gap).toBe(1)
      expect(await labels(ui)).toEqual(expect.arrayContaining(['▲ page', '▼ page', 'collapse', 'open', 'copy']))
      await ui.press({ key: 'item/down' })
      expect((await texts(ui)).join('\n')).toContain('13–24/30')
      await ui.press({ key: 'item/toggle' })
      expect((await texts(ui)).join('\n')).not.toContain('│ rule')
      expect(await labels(ui)).toContain('expand')
      expect(await labels(ui)).not.toContain('▼ page')
    }
    await press(ui, `memory/${FILE}`)
    expect(await screen(ui)).not.toContain('rule 1')
    // opened again it starts at its top, open
    await press(ui, `memory/${FILE}`)
    expect(await screen(ui)).toContain('rule 1\n'.trim())
    await ui.unmount()
  })
}

test('an edited memory file, counted anew, is read again; an unmoved one is not', async ($, on) => {
  const lab = stand($, on, { extra: memory(), files: { [FILE]: 'old text' } })
  const ui = await lab.open()
  await openRow(ui, 'memory', FILE)
  lab.world.files[FILE] = 'new text'
  await lab.measured()
  expect(await body(ui, 'item')).toBe('old text')
  lab.world.extra = memory(9)
  await lab.measured()
  expect(await body(ui, 'item')).toBe('new text')
  await ui.unmount()
})

test('an unreadable memory file says so; a very long one says where it was cut', async ($, on) => {
  const lab = stand($, on, { extra: memory() })
  const ui = await lab.open()
  await openRow(ui, 'memory', FILE)
  expect(await body(ui, 'item')).toContain("Can't read it")
  await press(ui, `memory/${FILE}`)
  lab.world.files[FILE] = 'start'
  lab.world.fileSize = 300 * 1024
  await press(ui, `memory/${FILE}`)
  expect(await body(ui, 'item')).toBe('start\n(cut at 256 KiB: open the file for the rest)')
  await ui.unmount()
})

const skill = (tokens = 40) => ({ skills: { skillFrontmatter: [{ name: 'commit', tokens }, { name: 'review', tokens: 10 }] } })
const runSkill = async (lab: Any, id: string, words: string) => {
  await lab.ask(id, 'Skill', { skill: 'commit', args: '-m x' }, 'Launching skill: commit')
  await lab.answer(id, 'Skill', 'Launching skill: commit')
  await lab.store({ door: 'tool-message', origin: { kind: 'tool', tool: 'Skill' }, message: { type: 'user', role: 'user', isMeta: true, content: [{ type: 'text', text: words }] } }, { role: 'user', text: words })
}

test('a skill shows its listing, then its runs as they land, and links its file once run', async ($, on) => {
  const lab = stand($, on, { extra: skill() })
  await lab.attach('skill_listing', '- commit: Create a commit\n- review: Look', { agentId: 'agent-1' })
  await lab.attach('skill_listing', 'Skills:\n- commit: Create a git commit')
  const ui = await lab.open()
  await openRow(ui, 'skill', 'commit')
  expect(await body(ui, 'item')).toContain('commit: Create a git commit')
  expect((await body(ui, 'item')).replace(/\s+/g, ' ')).toContain('No run by the Skill tool in this transcript: its static tokens are the listing line above')
  expect(await links(ui)).toEqual([])
  expect(lab.world.reads.some(read => read.as === 'api')).toBe(false)
  await ($.skill as Any).prompt({ skill: 'commit', text: 'Stage the files.', path: '/home/me/.claude/skills/commit/SKILL.md' })
  await ($.skill as Any).prompt({ skill: 'review', text: 'Look.', path: '/home/me/.claude/skills/review/SKILL.md' })
  await runSkill(lab, 's1', 'Stage the files.')
  const text = await body(ui, 'item')
  for (const part of ['run 1 · args', '-m x', 'run 1 · result', 'Launching skill: commit', 'run 1 · body', 'Stage the files.']) expect(text).toContain(part)
  expect(await links(ui)).toEqual(['file:///home/me/.claude/skills/commit/SKILL.md'])
  await ui.unmount()
})

test('a listing from before the plugin loaded is read from the API form', async ($, on) => {
  const lab = stand($, on, { extra: skill(), api: [{ role: 'user', content: [{ type: 'text', text: '- commit: From the reminder' }] }] })
  await lab.attach('skill_listing', '- commit: A subagent listing', { agentId: 'agent-1' })
  const ui = await lab.open()
  await openRow(ui, 'skill', 'commit')
  expect(await body(ui, 'item')).toContain('commit: From the reminder')
  await press(ui, 'skill/review')
  expect((await body(ui, 'item')).replace(/\s+/g, ' ')).toContain("that listing isn't in the transcript")
  expect(await body(ui, 'item')).not.toContain('commit')
  await ui.unmount()
})

test('a count that only moves the window does not read the transcript again', async ($, on) => {
  const lab = stand($, on, { extra: skill(), messages: 100 })
  await runSkill(lab, 's1', 'w'.repeat(4_000))
  const ui = await lab.open()
  await openRow(ui, 'skill', 'commit')
  const reads = lab.world.reads.length
  lab.world.messages = 300 // the active column is rescaled
  await lab.measured()
  await ui.drawn()
  expect(lab.world.reads.length).toBe(reads)
  await ui.unmount()
})

test('a transcript that cannot be read says so', async ($, on) => {
  const lab = stand($, on, { extra: skill(), denied: true })
  const ui = await lab.open()
  await openRow(ui, 'skill', 'commit')
  expect(await body(ui, 'item')).toBe("Can't read the transcript.")
  await ui.unmount()
})

const MAIL = 'mcp__claude_ai_Mail__send'
const servers = { mcpTools: [{ name: MAIL, serverName: 'claude.ai Mail', tokens: 10, isLoaded: true }, { name: 'mcp__lin__make', serverName: 'Linear', tokens: 99, isLoaded: false }] }

test('a server\'s calls land on its listed row, live, with what its tools do', async ($, on) => {
  const lab = stand($, on, { extra: servers, tools: [{ name: MAIL, description: 'Sends mail.' }, { name: 'mcp__lin__make', description: 'Makes.' }, { name: 'Bash', description: 'Runs.' }] })
  const ui = await lab.open()
  await openRow(ui, 'mcp', 'claude.ai Mail')
  expect(await body(ui, 'item')).toBe('No call in the main transcript.\nabout · send\nSends mail.')
  await lab.call('m1', MAIL, { to: 'x' }, 'sent it')
  expect(await body(ui, 'item')).toContain('call 1 · send · input')
  expect(await body(ui, 'item')).toContain('sent it')
  await lab.call('m2', MAIL, { to: 'y' }, 'sent more')
  expect((await viewport(ui, 'item')).title).toBe('claude.ai Mail · newest first')
  expect(lab.world.toolLists).toBe(1) // listed once per opening
  await lab.call('l1', 'mcp__lin__make', {}, 'made') // a server with nothing loaded keeps its name
  await press(ui, 'mcp/Linear')
  expect(await body(ui, 'item')).toContain('call 1 · make · input')
  expect(lab.world.toolLists).toBe(2)
  expect(await links(ui)).toEqual([])
  await ui.unmount()
})

test('a refused tool list shows the calls alone and is asked for again', async ($, on) => {
  const lab = stand($, on, { tools: null })
  await lab.call('b1', 'Bash', { command: 'ls' }, 'files')
  const ui = await lab.open()
  await openRow(ui, 'tool', 'Bash')
  expect(await body(ui, 'item')).toContain('files')
  lab.world.tools = [{ name: 'Bash', description: 'Runs a command.' }]
  await lab.call('b2', 'Bash', { command: 'pwd' }, '/repo')
  const view = await viewport(ui, 'item')
  await ui.key({ key: 'end', in: 'item' })
  expect(view.total).toBeGreaterThan(8)
  expect(await body(ui, 'item')).toContain('Runs a command.')
  await ui.unmount()
})

test('a subagent\'s calls do not disturb an open tool row', async ($, on) => {
  const lab = stand($, on)
  await lab.call('b1', 'Bash', { command: 'ls' }, 'files')
  const ui = await lab.open()
  await openRow(ui, 'tool', 'Bash')
  const reads = lab.world.reads.length
  await lab.call('b2', 'Bash', {}, 'inner', 'agent-1')
  await ui.drawn()
  expect(lab.world.reads.length).toBe(reads)
  await ui.unmount()
})

test('a compaction makes an open row read afresh', async ($, on) => {
  const lab = stand($, on, { extra: skill() })
  await runSkill(lab, 's1', 'Old body.')
  const ui = await lab.open()
  await openRow(ui, 'skill', 'commit')
  expect(await body(ui, 'item')).toContain('Old body.')
  lab.world.rows = []
  await lab.compact()
  expect(await body(ui, 'item')).not.toContain('Old body.')
  await ui.unmount()
})

test('the open item survives a compaction that leaves its numbers alone, but reads again', async ($, on) => {
  const lab = stand($, on, { extra: servers })
  lab.world.rows = [{ role: 'assistant', text: '', toolUses: [{ tool: MAIL, input: {}, text: 'before' }], uuid: 'old' }]
  const ui = await lab.open()
  await openRow(ui, 'mcp', 'claude.ai Mail') // nothing tallied: only the compaction can drop the cached text
  expect(await body(ui, 'item')).toContain('before')
  lab.world.rows = []
  await lab.compact()
  expect(await body(ui, 'item')).toContain('No call in the main transcript.')
  await ui.unmount()
})

const reviewer = (id: string, startTime: number, more: Any = {}) => ({ id, type: 'reviewer', status: 'running', label: `working on ${id}`, startTime, tokenCount: 4_200, ...more })
const agentTypes = (source = 'projectSettings') => ({ agents: [{ agentType: 'reviewer', source, tokens: 200 }, { agentType: 'planner', source: 'userSettings', tokens: 100 }] })
const said = (text: string) => ({ role: 'assistant', text, toolUses: [] })

test('an agent row shows its agents, grows with their conversations, and its definition', async ($, on) => {
  const lab = stand($, on, {
    extra: agentTypes(), agents: [reviewer('a1', 1), { ...reviewer('x', 9), type: 'other' }], own: { a1: [said('Starting.')] },
    files: { '/repo/.claude/agents/reviewer.md': '# Reviews', '/home/me/.claude/agents/planner.md': '# Plans' }, env: { USERPROFILE: '/home/me' },
  })
  const ui = await lab.open()
  await openRow(ui, 'agent', 'reviewer')
  const text = await body(ui, 'item')
  for (const part of ['a1 · running · 4200 tokens', 'working on a1', 'Starting.', 'definition · /repo/.claude/agents/reviewer.md', 'Reviews']) expect(text).toContain(part)
  expect(text).not.toContain('working on x')
  lab.world.own.a1!.push(said('Half way.'))
  await lab.store({ agentId: 'a1', door: 'response', origin: { kind: 'model', model: 'm' }, message: { type: 'assistant', role: 'assistant', content: [{ type: 'text', text: 'Half way.' }] } })
  const grown = await body(ui, 'item')
  expect(grown.indexOf('Half way.')).toBeGreaterThan(-1)
  expect(grown.indexOf('Half way.')).toBeLessThan(grown.indexOf('Starting.')) // newest first
  expect((await viewport(ui, 'item')).title).toBe('reviewer · newest first')
  lab.world.own.a1!.push(said('Nearly done.'))
  await lab.store({ agentId: 'a1', door: 'response', origin: { kind: 'model', model: 'm' }, message: { type: 'assistant', role: 'assistant', content: [{ type: 'text', text: 'Nearly done.' }] } })
  expect(await body(ui, 'item')).toContain('Nearly done.')
  expect(lab.world.fileReads).toHaveLength(1) // the definition is read once per opening
  await press(ui, 'agent/planner')
  expect(await body(ui, 'item')).toContain('Plans')
  expect(await body(ui, 'item')).not.toContain('Reviews')
  await ui.unmount()
})

test('an agent row reads only the three agents it shows, forty rows each', async ($, on) => {
  const lab = stand($, on, { extra: agentTypes('plugin'), agents: [1, 2, 3, 4, 5].map(index => reviewer(`a${index}`, index)), own: { a5: [said('five')], a3: [said('three')] } })
  const ui = await lab.open()
  await openRow(ui, 'agent', 'reviewer')
  const asked = lab.world.reads.filter(read => read.agentId)
  expect(asked.map(read => read.agentId).sort()).toEqual(['a3', 'a4', 'a5'])
  expect(asked[0].last).toBe(40)
  await ui.key({ key: 'end', in: 'item' })
  const text = await body(ui, 'item')
  expect(text).toContain('2 older agents not shown.')
  expect(text).toContain('No definition file found')
  expect(lab.world.fileReads).toEqual([])
  await ui.unmount()
})

for (const surface of ['terminal', 'mobile']) {
  test(`on ${surface} Conversation rows open the texts they count, as they arrive`, async ($, on) => {
    const lab = stand($, on)
    await lab.prompt('please look')
    await lab.say('I looked.')
    await lab.call('b', 'Bash', {}, 'tool words')
    await lab.store({ door: 'hook-context', origin: { kind: 'hook' }, message: { type: 'user', role: 'user', content: [{ type: 'text', text: 'hook words' }] } })
    await lab.say('inner words') // then one of a subagent's, which is not this window's
    await lab.store({ agentId: 'a', door: 'response', origin: { kind: 'model', model: 'm' }, message: { type: 'assistant', role: 'assistant', content: [{ type: 'text', text: 'subagent words' }] } })
    const ui = await lab.open(surface)
    const shown = async () => surface === 'terminal' ? body(ui, 'item') : (await texts(ui)).filter(text => text.startsWith('│')).join('\n')
    await openRow(ui, 'conversation', 'prompt')
    expect(await shown()).toContain('please look')
    expect(await shown()).not.toContain('I looked.')
    await press(ui, 'conversation/hook hook-context')
    expect(await shown()).toContain('hook words')
    await press(ui, 'conversation/assistant text')
    let text = await shown()
    expect(text.indexOf('inner words')).toBeLessThan(text.indexOf('I looked.'))
    expect(text).not.toContain('subagent words')
    expect(text).not.toContain('tool words')
    await lab.say('One more thing.')
    expect(await shown()).toContain('One more thing.')
    // a compaction drops what came before it and keeps what lands while it runs
    lab.world.compact = async (e: Any) => (await lab.say('said meanwhile'), { messages: e.messages })
    await lab.compact()
    await lab.say('and after')
    text = await shown()
    expect(text).toContain('said meanwhile')
    expect(text).toContain('and after')
    expect(text).not.toContain('One more thing.')
    await ui.unmount()
  })
}

test('one item is open at a time, each from its own top', async ($, on) => {
  const lab = stand($, on, { extra: { ...memory(), ...skill() }, files: { [FILE]: thirty } })
  const ui = await lab.open()
  await openRow(ui, 'memory', FILE)
  await ui.key({ key: 'pagedown', in: 'item' })
  expect(await range(ui, 'item')).toBe('13-24/30')
  await openRow(ui, 'skill', 'commit')
  expect((await viewport(ui, 'item')).title).toBe('commit')
  await press(ui, `memory/${FILE}`)
  expect(await range(ui, 'item')).toBe('1-12/30')
  await ui.unmount()
})

for (const turns of [0, 1]) {
  test(`with ${turns} past window(s) the wheel moves exactly the rows it is over`, async ($, on) => {
    const lab = stand($, on, { extra: memory(), files: { [FILE]: thirty } })
    for (let index = 0; index < turns; index += 1) { await lab.start('t'); await lab.end('t') }
    for (let index = 0; index < 12; index += 1) await lab.step('sub', index, { agentId: `agent-${index}` })
    const ui = await lab.open()
    await openRow(ui, 'memory', FILE)
    // head 4, scrub bar if any, table lines up to the file's own, the viewport's title row
    const above = (await blocks(ui))[0]!.props.rows.length
    const first = 4 + turns + above + 1
    const taken: number[] = []
    for (let row = 0; row < 80; row += 1) if (!(await lab.wheel(row, 1))) taken.push(row)
    expect(taken).toEqual([...Array.from({ length: 12 }, (_, index) => first + index), 73, 74, 75, 76, 77, 78])
    expect(await range(ui, 'item')).toBe('13-24/30')
    expect(await range(ui, 'shifts')).toBe('7-12/12')
    await ui.unmount()
    const again = await lab.mount() // the pane at its top once more
    expect(await lab.wheel(first, 1)).toBe(false)
    await again.pointer({ type: 'down', x: 0, y: 0, button: 'left', in: 'item' }) // collapsed: nothing to scroll
    expect((await viewport(again, 'item')).collapsed).toBe(true)
    expect(await lab.wheel(first, 1)).toBe(true)
    await again.unmount()
  })
}
