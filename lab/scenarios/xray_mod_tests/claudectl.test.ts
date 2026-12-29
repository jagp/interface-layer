// When xray-mod registers its claudectl:// handler, and when it must not.
import { expect } from 'claude-code/testing'
import { commandValue, ensureHandler, isWindowsPath, launcherOf, PROTOCOL_KEY, registerArgv } from './claudectl-install'
import { settle, stand, test } from './lab.kit'

type Any = any
const VBS = 'C:\\Users\\me\\.claude\\claudectl.vbs'
const answer = (command: string) => `\r\nHKEY_CLASSES_ROOT\\claudectl\\shell\\open\\command\r\n    (Standard)    REG_SZ    ${command}\r\n\r\n`
const REGISTERED = answer(`"C:\\Windows\\System32\\wscript.exe" "${VBS}" "%1"`)
// A Windows machine: what the protocol key says before and after a registration.
const machine = ({ before, after = before, control = 0, launcher = true, exit = 0, stderr = '' }: { before?: string; after?: string; control?: number; launcher?: boolean | 'refused'; exit?: number; stderr?: string }) => {
  const ran: string[][] = []
  const said: [string, string | undefined][] = []
  let key = before
  return {
    ran, said, host: {
      run: async (argv: readonly string[]) => {
        ran.push([...argv])
        if (argv[0] !== 'reg') { key = after; return { exitCode: exit, stdout: '', stderr } }
        if (argv[2] === PROTOCOL_KEY) return { exitCode: key === undefined ? 1 : 0, stdout: key ?? '' }
        return { exitCode: control, stdout: '' }
      },
      exists: async (path: string) => { if (launcher === 'refused') throw new Error('refused'); return launcher && path === VBS },
      log: (text: string, to?: Any) => { said.push([text, to]) },
    },
  }
}
const WIN = { pluginRoot: 'C:\\plugins\\xray-mod', jumpTarget: 'claudectl', isInteractive: true }
const scripts = (ran: string[][]) => ran.filter(argv => argv[0] === 'powershell.exe').length

test('it does nothing off Windows, in a script run, or with another jump target', async () => {
  for (const change of [{ pluginRoot: '/home/me/xray-mod' }, { isInteractive: false }, { jumpTarget: 'os' }, { jumpTarget: 'vscode' }]) {
    const { host, ran, said } = machine({})
    expect(await ensureHandler(host, { ...WIN, ...change })).toBe('skipped')
    expect([ran, said]).toEqual([[], []])
  }
  expect([isWindowsPath('C:\\x'), isWindowsPath('d:/x'), isWindowsPath('/c/x'), isWindowsPath('\\\\host\\x')]).toEqual([true, true, false, false])
})

test('a handler already there is left alone, whoever put it there', async () => {
  const { host, ran, said } = machine({ before: REGISTERED })
  expect(await ensureHandler(host, WIN)).toBe('present')
  expect(ran).toEqual([['reg', 'query', PROTOCOL_KEY, '/ve']])
  expect(said).toEqual([])
})

test('a key that names no launcher there is left alone, said in the debug log only', async () => {
  for (const one of [{ before: REGISTERED, launcher: false }, { before: REGISTERED, launcher: 'refused' as const }, { before: answer('"C:\\other.exe" "%1"') }, { before: '' }]) {
    const { host, ran, said } = machine(one)
    expect(await ensureHandler(host, WIN)).toBe('foreign')
    expect(scripts(ran)).toBe(0)
    expect(said.map(line => line[1])).toEqual(['debug'])
  }
})

test('a registry that cannot be read is no proof of absence', async () => {
  const { host, ran, said } = machine({ control: 1 })
  expect(await ensureHandler(host, WIN)).toBe('unknown')
  expect(scripts(ran)).toBe(0)
  expect(said.map(line => line[1])).toEqual(['debug'])
})

test('no handler: it registers one, looks again, and tells the person', async () => {
  const { host, ran, said } = machine({ after: REGISTERED })
  expect(await ensureHandler(host, WIN)).toBe('registered')
  expect(scripts(ran)).toBe(1)
  expect(ran.at(-1)).toEqual(['reg', 'query', PROTOCOL_KEY, '/ve'])
  expect(said).toHaveLength(1)
  expect(said[0]![0]).toContain('registered claudectl://')
  expect(said[0]![1]).toBeUndefined()
})

test('a registration that leaves no handler is a failure, whatever its exit code', async () => {
  const quiet = machine({})
  expect(await ensureHandler(quiet.host, WIN)).toBe('failed')
  expect(quiet.said[0]![0]).toContain('no handler after the run')
  const loud = machine({ exit: 5, stderr: ' blocked by policy \n' })
  expect(await ensureHandler(loud.host, WIN)).toBe('failed')
  expect(loud.said[0]![0]).toContain('(exit 5): blocked by policy')
})

test('the registry\'s answer is read in any language', () => {
  expect(commandValue(REGISTERED)).toBe(`"C:\\Windows\\System32\\wscript.exe" "${VBS}" "%1"`)
  expect(commandValue('  (x)  REG_EXPAND_SZ  "%SystemRoot%\\a.exe"  ')).toBe('"%SystemRoot%\\a.exe"')
  expect(commandValue('ERROR')).toBeUndefined()
  expect(launcherOf(`wscript "${VBS.toUpperCase()}"`)).toBe(VBS.toUpperCase())
  expect(launcherOf('"a.exe" "%1"')).toBeUndefined()
})

test('the register script is run quoted, and leaves no statusline backup of its own', () => {
  const argv = registerArgv("C:\\it's ‘my’ plugin\\")
  expect(argv.slice(0, -1)).toEqual(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command'])
  const steps = argv.at(-1)!.split('; ')
  expect(steps[0]).toContain("'.claude\\statusline.js.pre-claudectl.bak'")
  expect(steps[1]).toBe('$hadBackup = Test-Path $backup')
  expect(steps[2]).toBe("& 'C:\\it''s ‘‘my’’ plugin\\claudectl\\claudectl-register.ps1'")
  expect(steps[3]).toMatch(/^if \(-not \$hadBackup -and \(Test-Path \$backup\)\) \{ Remove-Item .*\$backup \}$/)
})

// Through the session's start.
const HERE = (import.meta as Any).url as string
const onWindows = /^file:\/\/\/[A-Za-z]:/.test(HERE)
for (const [name, options, isInteractive] of [['by default', {}, true], ['with jumpTarget os', { options: { jumpTarget: 'os' } }, true], ['in a -p run', {}, false]] as const) {
  test(`${name} a session start ${name === 'by default' ? 'checks the handler on Windows' : 'asks nothing'}, and registers its commands`, options as Any, async ($, on) => {
    const ran: string[][] = []
    ;(on as Any)('process.run', (_: Any, e: Any) => (ran.push([...e.argv]), { value: { exitCode: 0, stdout: REGISTERED, stderr: '' } }))
    ;(on as Any)('fs.exists', () => ({ value: true }))
    ;(on as Any)('session.start', (_: Any, e: Any) => ({ cwd: e.cwd }))
    const lab = stand($, on)
    await ($.session as Any).start({ cwd: '/work', surface: 'terminal', isInteractive })
    await settle()
    expect(ran).toEqual(onWindows && name === 'by default' ? [['reg', 'query', PROTOCOL_KEY, '/ve']] : [])
    expect(lab.world.commands).toEqual(expect.arrayContaining(['xray-mod', 'xrm', 'xray-mod-attribution', 'xray-mod-turns']))
    expect(lab.world.commands).not.toContain('xray-mod-count')
  })
}
