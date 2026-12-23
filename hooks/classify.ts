export type Kind = 'light' | 'normal' | 'heavy'
export type Shell = 'bash' | 'powershell'

type Word = { text: string; quoted: boolean; quotedStart: boolean }

// `called` marks a PowerShell segment that starts with the call operator.
type Segment = { words: Word[]; called: boolean }

type Scan = {
  text: string
  shell: Shell
  segments: Segment[]
  heredocs: { tag: string; stripTabs: boolean; isLiteral: boolean }[]
  unbalanced: boolean
  // A command was sent to the background with `&`.
  isDetached: boolean
  depth: number
}

const MAX_DEPTH = 50

const RANK: Record<Kind, number> = { light: 0, normal: 1, heavy: 2 }

const heaviest = (kinds: Kind[]): Kind =>
  kinds.reduce<Kind>((worst, kind) => (RANK[kind] > RANK[worst] ? kind : worst), 'light')

const set = (names: string) => new Set(names.split(' '))

// Reading, navigating and stopping things must keep working while the PC is
// overloaded: they cost nothing, and stopping a process is how it recovers.
const LIGHT = set(
  'ls dir cat bat head tail less more wc pwd cd pushd popd echo printf which where type file stat ' +
    'date true false test [ [[ sleep sort uniq cut tr jq grep egrep fgrep rg ag ps top tasklist df du ' +
    'free uname whoami hostname id env basename dirname realpath readlink diff cmp md5sum sha256sum ' +
    'mkdir touch export set unset nvidia-smi lsof netstat ss ping ' +
    'kill pkill killall pgrep pidof taskkill tskill stop-process stop-job stop-service spps kill-port ' +
    'foreach-object sort-object measure-object group-object write-output write-host test-path ' +
    'resolve-path split-path join-path set-location start-sleep new-object ' +
    '? % select sort measure ft fl gci gc gps sls ' +
    'findstr exit break continue wait read tree seq tee push-location pop-location ' +
    // A request, which is also how programs are asked to close, and small changes to files.
    'curl wget invoke-webrequest invoke-restmethod iwr irm cp mv rm rmdir ln chmod sed ' +
    'copy-item move-item remove-item rename-item new-item set-content add-content clear-content ' +
    'copy move ren del erase rd ri ni cpi mi rni',
)

/** With a whole folder, or many files at once, these keep the disk busy. */
const CHANGES = set('cp mv rm rmdir ln chmod copy-item move-item remove-item copy move del erase rd ri cpi mi')
const WHOLE_FOLDER = {
  bash: /^(-[a-z]*[ra][a-z]*|--recursive|--archive|\/\/?s)$/i,
  powershell: /^(-r[a-z]*(:(?!\$false).*)?|\/\/?s)$/i,
}
const WHOLE_SITE = /^(-[a-zA-Z]*[rm][a-zA-Z]*|--recursive|--mirror)$/
const IN_PLACE = /^(-[a-z]*i|--in-place)/i

/** Whether it changes files, or may: a shell of its own can run anything. */
function isChange(words: Word[]): boolean {
  const name = baseName(words[0]?.text ?? '').toLowerCase().replace(/\.exe$/, '')
  if (name === 'sed') return words.some(word => !word.quoted && IN_PLACE.test(word.text))

  return CHANGES.has(name) || /^(ba|z)?sh$|^pwsh$|^powershell$|^cmd$/.test(name)
}

const LIGHT_CMDLET = /^(get|select|where|format|out|convertto|convertfrom)-/

const HEAVY = set(
  'npx tsc vite webpack rollup esbuild jest vitest playwright cypress pytest unittest tox nox conda ' +
    'poetry uv cargo rustc gradle gradlew mvn mvnw javac msbuild cmake make ninja clang gcc g++ cl ' +
    'ffmpeg blender handbrakecli magick ollama whisper 7z robocopy winget choco compress-archive ' +
    'expand-archive bunx pnpx pyinstaller nuitka torchrun',
)

/** Subcommands that make a tool heavy, and the options whose value precedes them. */
const HEAVY_SUBCOMMANDS = new Map<string, { subs: Set<string>; valued: Set<string> }>()

for (const [tools, subs, valued] of [
  ['npm pnpm yarn bun', 'ci i install add test t build run exec dlx x start', '--prefix --filter --cwd --workspace -C -F -w'],
  ['pip pip3', 'install wheel download', '--python --proxy'],
  ['next turbo nx ng astro nuxt gatsby expo', 'build test run export run-many affected', ''],
  ['go', 'build test install run', '-C'],
  ['dotnet', 'build test publish run restore pack', ''],
]) {
  for (const tool of tools.split(' ')) {
    HEAVY_SUBCOMMANDS.set(tool, { subs: set(subs), valued: set(valued) })
  }
}

const GIT_LIGHT = set(
  'status log diff show branch rev-parse remote config ls-files ls-tree blame describe tag add ' +
    'restore reset checkout switch stash grep reflog shortlog rev-list cat-file for-each-ref',
)
const GIT_HEAVY = set('clone gc fsck lfs')
const GIT_VALUED = set('-C -c --git-dir --work-tree --namespace')

const DOCKER_LIGHT = set('ps ls stop kill rm pause logs images inspect')
const COMPOSE_LIGHT = set('down stop kill rm pause ps ls logs')
const DOCKER_HEAVY = set('build run pull')
const DOCKER_VALUED = set('-H --host --context -f --file -p --project-name --profile --env-file')

/** What the heavy tools do that costs nothing, or that gives memory back. */
const RELIEF: Record<string, Set<string>> = {
  ollama: set('stop ps list ls show'),
  gradle: set('--stop --status'),
  gradlew: set('--stop --status'),
  conda: set('activate deactivate list info'),
  winget: set('list search show'),
  choco: set('list search info'),
  pm2: set('stop kill delete list ls status logs'),
  sc: set('stop query queryex'),
  net: set('stop'),
}

/** Programs that run another one, and their options that take a value. */
const WRAPPERS: Record<string, Set<string>> = {
  sudo: set('-u -g'),
  env: set('-u -C'),
  nohup: set(''),
  time: set('-o -f'),
  command: set(''),
  exec: set('-a'),
  nice: set('-n'),
  timeout: set('-k -s'),
  xargs: set('-I -n -P -L -d -E -s -a'),
  start: set(''),
  corepack: set(''),
  'cross-env': set(''),
  winpty: set(''),
  stdbuf: set('-i -o -e'),
}

/** Tools whose argument may be another program: `yarn jest`, `npx kill-port`. */
const RUNNERS = set('npx bunx pnpx yarn pnpm bun')

const BASH_PREFIXES = set('do then else elif if while until ! {')
const BASH_CLOSERS = set('for done fi esac }')
const PS_KEYWORDS = set('foreach if elseif else while try catch finally do switch function param')

const INTERPRETERS = set('python python3 py node deno bun ts-node tsx bash sh zsh pwsh powershell')
const LONG_SCRIPT = /^(train|finetune|benchmark|stress)[^/\\]*\.(py|js|mjs|ts|ps1|sh)$/i

const baseName = (path: string) => path.slice(Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1)

const isSpace = (char: string) => char === ' ' || char === '\t' || char === '\r'

/** Index after the bodies of the heredocs opened on the line that ends at `from`. */
function skipHeredocs(scan: Scan, from: number): number {
  let at = from

  for (const { tag, stripTabs, isLiteral } of scan.heredocs.splice(0)) {
    const start = at
    let bodyEnd = at
    while (at < scan.text.length) {
      const newline = scan.text.indexOf('\n', at)
      const end = newline === -1 ? scan.text.length : newline
      let line = scan.text.slice(at, end).replace(/\r$/, '')
      if (stripTabs) line = line.replace(/^\t+/, '')
      bodyEnd = at
      at = end + 1
      if (line === tag) break
      bodyEnd = at
    }
    // The shell still runs the `$(...)` in a body whose tag is not quoted.
    if (isLiteral) continue
    const body = { ...scan, text: scan.text.slice(start, bodyEnd), heredocs: [] }
    for (let i = 0; i < body.text.length; ) {
      if (body.text[i] === '\\') i += 2
      else if (body.text.startsWith('$((', i)) i += 3
      else if (body.text.startsWith('$(', i)) i = scanCommands(body, i + 2, ')')
      else if (body.text[i] === '`') i = scanCommands(body, i + 1, '`')
      else i += 1
    }
  }

  return at
}

/**
 * Splits the text from `from` into segments until `closer`, pushing nested
 * commands as segments of their own. Returns the index after the closer.
 */
function scanCommands(scan: Scan, from: number, closer: string): number {
  const { text, shell } = scan
  const isBash = shell === 'bash'
  let words: Word[] = []
  let word = null as Word | null
  let called = false
  let isTarget = false
  let at = from

  const add = (chars: string, quoted = false) => {
    word ??= { text: '', quoted: false, quotedStart: quoted }
    word.text += chars
    if (quoted) word.quoted = true
  }
  const endWord = () => {
    if (!word) return
    if (!isTarget) words.push(word)
    isTarget = false
    word = null
  }
  const endSegment = () => {
    endWord()
    if (words.length > 0) scan.segments.push({ words, called })
    words = []
    called = false
    isTarget = false
  }
  const nested = (start: number, end: string): number => {
    if (scan.depth >= MAX_DEPTH) {
      scan.unbalanced = true

      return text.length
    }
    scan.depth += 1
    const next = scanCommands(scan, start, end)
    scan.depth -= 1

    return next
  }
  const placeholder = (shape: string) => {
    endWord()
    add(shape)
    endWord()
  }
  const doubleQuoted = (start: number): number => {
    const escape = isBash ? '\\' : '`'
    let i = start
    add('', true)

    while (i < text.length) {
      const char = text[i]
      const after = text[i + 1] ?? ''
      if (char === '"') return i + 1
      if (char === escape && (!isBash || '$`"\\\n'.includes(after))) {
        add(after, true)
        i += 2
      } else if (char === '$' && after === '(') {
        add('$', true)
        i = nested(i + 2, ')')
      } else if (char === '`') {
        add('$', true)
        i = nested(i + 1, '`')
      } else {
        add(char, true)
        i += 1
      }
    }
    scan.unbalanced = true

    return i
  }

  while (at < text.length) {
    const char = text[at]
    const after = text[at + 1] ?? ''

    if (char === closer) {
      // In bash `}` closes a block only where a command could start.
      if (char !== '}' || !isBash || (!word && words.length === 0)) {
        endSegment()

        return at + 1
      }
    }

    if (isSpace(char)) {
      endWord()
      at += 1
    } else if (char === '#' && !word) {
      const newline = text.indexOf('\n', at)
      at = newline === -1 ? text.length : newline
    } else if (!isBash && char === '<' && after === '#') {
      const end = text.indexOf('#>', at + 2)
      at = end === -1 ? text.length : end + 2
    } else if (char === '\n') {
      endSegment()
      at = skipHeredocs(scan, at + 1)
    } else if (!isBash && char === '@' && /^@["'][ \t\r]*\n/.test(text.slice(at, at + 40))) {
      const end = text.indexOf('\n' + after + '@', at + 2)
      if (end === -1) scan.unbalanced = true
      add('', true)
      at = end === -1 ? text.length : end + 3
    } else if (isBash && char === '$' && after === "'") {
      // In `$'...'` a backslash keeps a quote inside.
      const quoted = /^\$'((?:[^'\\]|\\[^])*)'/.exec(text.slice(at))
      if (!quoted) scan.unbalanced = true
      add(quoted ? quoted[1] : '', true)
      at = quoted ? at + quoted[0].length : text.length
    } else if (char === "'") {
      const end = text.indexOf("'", at + 1)
      if (end === -1) scan.unbalanced = true
      add(text.slice(at + 1, end === -1 ? text.length : end), true)
      at = end === -1 ? text.length : end + 1
    } else if (char === '"') {
      at = doubleQuoted(at + 1)
    } else if (char === (isBash ? '\\' : '`')) {
      // An escaped newline only continues the line.
      if (after === '\r' && text[at + 2] === '\n') at += 3
      else {
        if (after !== '\n') add(after)
        at += 2
      }
    } else if (char === '`') {
      add('$')
      at = nested(at + 1, '`')
    } else if (isBash && text.startsWith('$((', at) && text.indexOf('))', at + 3) !== -1) {
      add('$')
      at = text.indexOf('))', at + 3) + 2
    } else if (char === '$' && after === '(') {
      add('$')
      at = nested(at + 2, ')')
    } else if (char === '$' && after === '{') {
      const end = text.indexOf('}', at + 2)
      add(text.slice(at, end === -1 ? text.length : end + 1))
      at = end === -1 ? text.length : end + 1
    } else if ((char === '<' || char === '>') && after === '(') {
      placeholder('()')
      at = nested(at + 2, ')')
    } else if (char === '(') {
      endWord()
      at = nested(at + 1, ')')
      placeholder('()')
    } else if (char === '{' && (!isBash || (!word && /\s/.test(after)))) {
      endWord()
      at = nested(at + 1, '}')
      placeholder('{}')
    } else if (isBash && text.startsWith('<<', at) && after === '<' && text[at + 2] !== '<') {
      const opener = /^<<(-?)[ \t]*(['"]?)\\?([^\s'"<>;&|()]+)\2/.exec(text.slice(at))
      if (opener) scan.heredocs.push({ tag: opener[3], stripTabs: opener[1] === '-', isLiteral: opener[2] !== '' })
      endWord()
      at += opener ? opener[0].length : 2
    } else if (char === '<' || char === '>' || (char === '&' && after === '>')) {
      // A file descriptor before the arrow is part of the redirection.
      if (word && !word.quoted && /^(\d|\*)$/.test(word.text)) word = null
      endWord()
      while (at < text.length && '<>&'.includes(text[at])) at += 1
      if (text[at] === '|') at += 1
      isTarget = true
    } else if ((char === '&' || char === '|') && after === char) {
      endSegment()
      at += 2
    } else if (!isBash && char === '&') {
      // The call operator, also after `=`; a trailing `&` leaves nothing to call.
      endSegment()
      called = true
      at += 1
      if (/^\s*$/.test(text.slice(at))) scan.isDetached = true
    } else if (isBash && char === '|' && after === '&') {
      endSegment()
      at += 2
    } else if (isBash && char === '&') {
      // With nothing before it, it is PowerShell's call operator read as bash.
      // Inside `((...))` or `[[...]]` it is not a separator either.
      const isTest = /(\(\(|\[\[)(?:(?!\)\)|\]\])[^])*$/.test(text.slice(0, at))
      if ((word || words.length > 0) && !isTest) scan.isDetached = true
      endSegment()
      at += 1
    } else if (char === ';' || char === '|' || char === ')' || (!isBash && char === '}')) {
      endSegment()
      at += 1
    } else {
      add(char)
      at += 1
    }
  }

  if (closer !== '') scan.unbalanced = true
  endSegment()

  return at
}

/** The first argument that is not an option, skipping the values of `valued`. */
function subcommand(args: Word[], valued: Set<string>): { name: string; rest: Word[] } {
  for (let i = 0; i < args.length; i += 1) {
    const { text, quoted } = args[i]
    if (!quoted && valued.has(text)) i += 1
    else if (!text.startsWith('-')) {
      return { name: quoted ? '' : text.toLowerCase(), rest: args.slice(i + 1) }
    }
  }

  return { name: '', rest: [] }
}

function classifyDocker(args: Word[], isCompose: boolean): Kind {
  const { name, rest } = subcommand(args, DOCKER_VALUED)
  if (!isCompose && name === 'compose') return classifyDocker(rest, true)
  if (!isCompose && (name === 'container' || name === 'buildx')) return classifyDocker(rest, false)
  if (name === 'exec') {
    const at = rest.findIndex(arg => !arg.text.startsWith('-'))

    return at === -1 ? 'normal' : heaviest(['normal', classifyWords(rest.slice(at + 1), 'bash', false)])
  }
  if (isCompose) {
    if (name === 'up' || name === 'build' || name === 'run') return 'heavy'

    return COMPOSE_LIGHT.has(name) ? 'light' : 'normal'
  }
  if (DOCKER_HEAVY.has(name)) return 'heavy'

  return DOCKER_LIGHT.has(name) ? 'light' : 'normal'
}

function classifyFind(args: Word[]): Kind {
  const kinds: Kind[] = []

  for (let i = 0; i < args.length; i += 1) {
    const { text, quoted } = args[i]
    if (quoted) continue
    if (text === '-delete') kinds.push('normal')
    if (!/^-(exec|ok)(dir)?$/.test(text)) continue
    let end = i + 1
    while (end < args.length && args[end].text !== ';' && args[end].text !== '+') end += 1
    const run = args.slice(i + 1, end)
    kinds.push(isChange(run) ? 'normal' : 'light', classifyWords(run, 'bash', false))
    i = end
  }

  return heaviest(kinds)
}

/** The command that `bash -c`, `pwsh -Command` or `cmd /c` carries, if any. */
function classifyInline(name: string, args: Word[]): Kind | null {
  const isPosix = name === 'bash' || name === 'sh' || name === 'zsh'
  const flag = isPosix ? /^-[a-z]*c$/i : name === 'cmd' ? /^\/\/?c$/i : /^-(c|command)$/i
  const at = args.findIndex(arg => !arg.quoted && flag.test(arg.text))
  if (at === -1) return null
  const rest = args.slice(at + 1)
  if (rest.length === 0) return 'normal'
  const script =
    isPosix || rest.length === 1
      ? rest[0].text
      : rest.map(arg => (arg.quoted ? `"${arg.text}"` : arg.text)).join(' ')

  // What a substitution gives is run, and nothing here can tell what it is.
  if (/^\s*(\(\)|\$(\w*\s*$|[^\w:{?]))/.test(script)) return 'normal'

  // What `cmd /c` carries starts with a program, quoted or not, never an expression.
  return classifyScript(script, isPosix ? 'bash' : 'powershell', name === 'cmd')
}

/** The load of one program with its arguments. */
function classifyProgram(program: Word, args: Word[], shell: Shell): Kind {
  const file = baseName(program.text).toLowerCase()
  const name = file.replace(/\.(exe|cmd|bat|ps1)$/, '')
  const has = (pattern: RegExp) => args.some(arg => !arg.quoted && pattern.test(arg.text))

  // A script of the project's own may do anything, whatever it is called.
  const isOwn =
    /\.(ps1|sh|cmd|bat)$/.test(file) ||
    (file.length < program.text.length && !/^([\\/]|[a-z]:)/i.test(program.text))

  if (args.length === 1 && has(/^(--version|--help|-h)$/)) return 'light'
  if (Object.hasOwn(RELIEF, name) && RELIEF[name].has(args[0]?.text.toLowerCase() ?? '')) return 'light'
  if (name === 'eval' || name === 'iex' || name === 'invoke-expression') {
    const inner = classifyScript(args.map(arg => arg.text).join(' '), name === 'eval' ? 'bash' : 'powershell', false)

    // It may be the value of a variable, which nothing here can tell.
    return heaviest(['normal', inner])
  }
  if (name === 'invoke-cimmethod') return args.some(arg => /^terminate$/i.test(arg.text)) ? 'light' : 'normal'
  if (LONG_SCRIPT.test(file)) return 'heavy'

  if (name === 'bash' || name === 'sh' || name === 'zsh' || name === 'pwsh' || name === 'powershell' || name === 'cmd') {
    const inline = classifyInline(name, args)
    if (inline) return inline
  }
  if (/^(python|py)[\d.]*$/.test(name)) {
    for (let i = 0; i < args.length; i += 1) {
      if (args[i].text === '-m' && args[i + 1]?.text === 'build') return 'heavy'
      if (args[i].text === '-m' && args[i + 1]) return classifyProgram(args[i + 1], args.slice(i + 2), shell)
      if (args[i].text === '-W' || args[i].text === '-X') i += 1
      else if (!args[i].text.startsWith('-')) break
    }
  }
  if (name === 'git') {
    const { name: sub } = subcommand(args, GIT_VALUED)
    if (GIT_HEAVY.has(sub)) return 'heavy'

    return GIT_LIGHT.has(sub) ? 'light' : 'normal'
  }
  if (name === 'docker' || name === 'podman') return classifyDocker(args, false)
  if (name === 'docker-compose' || name === 'podman-compose') return classifyDocker(args, true)
  if (name === 'find') return classifyFind(args)
  if (name === 'awk' && args.some(arg => /\bsystem\s*\(/.test(arg.text))) return 'normal'
  if (name === 'wsl') return /^(--shutdown|--terminate|-t)$/.test(args[0]?.text ?? '') ? 'light' : 'normal'
  if (name === 'awk') return has(IN_PLACE) ? 'normal' : 'light'
  if (!isOwn && CHANGES.has(name) && has(WHOLE_FOLDER[shell])) return 'normal'
  if (name === 'wget' && has(WHOLE_SITE)) return 'normal'
  if (!isOwn && (LIGHT.has(name) || (shell === 'powershell' && LIGHT_CMDLET.test(name)))) return 'light'
  if (name === 'node') {
    if (has(/^--test$/)) return 'heavy'
    const at = args.findIndex(arg => !arg.text.startsWith('-'))
    const tool = /node_modules[\\/](?:\.bin[\\/]|@[^\\/]+[\\/])?([\w.-]+)/.exec(args[at]?.text ?? '')
    if (tool) return heaviest(['normal', classifyProgram({ text: tool[1], quoted: false, quotedStart: false }, args.slice(at + 1), shell)])
  }
  if (name === 'yarn' && args[0]?.text === 'workspace') return classifyProgram(program, args.slice(2), shell)
  // `npm run` alone only lists the scripts.
  if (/^(npm|pnpm|yarn|bun)$/.test(name) && args.length === 1 && args[0].text === 'run') return 'normal'
  if (RUNNERS.has(name)) {
    const { name: tool } = subcommand(args, HEAVY_SUBCOMMANDS.get(name)?.valued ?? set('-p --package'))
    if (tool === 'kill-port') return 'light'
    if (HEAVY.has(tool) || (name === 'yarn' && args.length === 0)) return 'heavy'
  }
  if (HEAVY.has(name)) return 'heavy'

  const tool = HEAVY_SUBCOMMANDS.get(name)
  if (tool && tool.subs.has(subcommand(args, tool.valued).name)) return 'heavy'

  if (INTERPRETERS.has(name)) {
    const script = args.find(arg => !arg.text.startsWith('-'))
    if (script && LONG_SCRIPT.test(baseName(script.text))) return 'heavy'
  }

  return 'normal'
}

const START_PROCESS = set('start-process saps start')
const START_SWITCHES = ['wait', 'nonewwindow', 'nnw', 'passthru', 'usenewenvironment', 'loaduserprofile', 'confirm', 'whatif']
const START_PROGRAM = ['filepath', 'path', 'pspath']

/** PowerShell takes any start of a parameter's name for the whole of it. */
const isShortFor = (given: string, names: string[]) => names.some(name => name.startsWith(given.toLowerCase()))
/** `-Verb` is a parameter of its own, not short for `-Verbose`. */
const isSwitch = (given: string) => /^(verbose|vb|debug|db)$/i.test(given) || isShortFor(given, START_SWITCHES)

/** What `Start-Process` starts, with its parameters in any order. */
function classifyStart(args: Word[]): Kind {
  let program: Word | undefined
  const rest: Word[] = []
  let hasInnerQuotes = false

  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i]
    const parameter = arg.quoted ? null : /^-(\w+)(?::(.*))?$/.exec(arg.text)
    let value: Word | undefined = arg
    if (parameter) {
      if (parameter[2]) value = { ...arg, text: parameter[2] }
      else value = isSwitch(parameter[1]) ? undefined : args[(i += 1)]
    }
    if (!value) continue
    if (parameter ? isShortFor(parameter[1], START_PROGRAM) : !program) program = value
    else if (!parameter || /^a/i.test(parameter[1])) {
      // One text holds several arguments, and quotes inside it keep one whole.
      for (const [text, inner] of value.text.matchAll(/\\?"([^"]*?)\\?"|[^\s,"]+/g)) {
        const quoted = inner !== undefined
        hasInnerQuotes ||= quoted
        rest.push({ text: quoted ? inner : text, quoted, quotedStart: quoted })
      }
    }
  }

  if (!program) return 'normal'
  const kind = classifyProgram(program, rest, 'powershell')

  // Quotes within quotes are easily misread: such a command is never waved through.
  return kind === 'light' && hasInnerQuotes ? 'normal' : kind
}

/** The load of one segment: finds its command word behind keywords and wrappers. */
function classifyWords(words: Word[], shell: Shell, called: boolean): Kind {
  let at = 0
  let isMany = false

  if (shell === 'powershell' && !called) {
    const first = words[0]
    if (!first) return 'light'
    const equals = words.findIndex(word => !word.quoted && /^[+\-*/]?=$/.test(word.text))
    if (equals > 0 && words.slice(0, equals).every(word => /^([$[,]|\(\)$)/.test(word.text))) {
      return classifyWords(words.slice(equals + 1), shell, false)
    }
    const glued = /^\$[\w:.]+[+\-*/]?=(.*)$/.exec(first.text)
    if (glued && !first.quotedStart) {
      if (first.quoted || glued[1] === '') return 'light'

      return classifyWords([{ ...first, text: glued[1] }, ...words.slice(1)], shell, false)
    }
    if (/::start$/i.test(first.text)) return 'normal'
    // An expression, not a command. A digit counts only as a number, or a sum: `7z` runs.
    if (first.quotedStart || /^[$[@({]|^[+-]?\d[\d.]*([kmgt]b)?([-+*\/%,]([\d$([@].*)?)?$/i.test(first.text)) return 'light'
    if (START_PROCESS.has(first.text.toLowerCase())) return classifyStart(words.slice(1))
    if (PS_KEYWORDS.has(first.text.toLowerCase())) return 'light'
    if (/^(return|throw)$/i.test(first.text)) return classifyWords(words.slice(1), shell, false)
  }

  while (at < words.length) {
    const { text, quoted, quotedStart } = words[at]
    if (!quotedStart && /^[A-Za-z_]\w*\+?=/.test(text)) {
      at += 1
      continue
    }
    if (shell === 'bash' && !quoted) {
      if (BASH_CLOSERS.has(text)) return 'light'
      if (BASH_PREFIXES.has(text)) {
        at += 1
        continue
      }
    }

    const name = baseName(text).toLowerCase().replace(/\.exe$/, '')
    if (!Object.hasOwn(WRAPPERS, name)) break
    at += 1
    if (name === 'xargs') isMany = true
    // `command -v x` only looks x up.
    if (name === 'command' && /^-[vV]$/.test(words[at]?.text ?? '')) return 'light'
    while (at < words.length) {
      const option = words[at].text
      // `start` takes cmd switches and an optional empty window title.
      if (name === 'start' && (option === '' || /^\/[a-z]+$/i.test(option))) at += 1
      else if (option.startsWith('-')) at += WRAPPERS[name].has(option) ? 2 : 1
      else break
    }
    if (name === 'timeout') at += 1
  }

  const program = words[at]
  if (!program) return 'light'
  // What a block or a group runs is classed as segments of its own.
  if (!program.quoted && (program.text === '()' || program.text === '{}')) return 'light'

  const kind = classifyProgram(program, words.slice(at + 1), shell)

  return isMany && isChange(words.slice(at)) ? heaviest(['normal', kind]) : kind
}

/** How much a shell command is likely to load the PC. */
export function classify(command: string, shell: Shell = 'bash'): Kind {
  return classifyScript(command, shell, false)
}

/** Whether what it starts goes on after the command itself has ended. */
export function leavesRunning(command: string, shell: Shell = 'bash'): boolean {
  const { segments, isDetached } = scanScript(command, shell)
  const first = segments.map(({ words }) => words[0]?.text.toLowerCase() ?? '')
  if (isDetached) return !first.includes('wait')
  if (first.some(name => name === 'start-job' || name === 'start-threadjob')) {
    return !first.some(name => name === 'wait-job' || name === 'receive-job')
  }

  return segments.some(({ words }) => {
    // `start` may come after `cmd /c`.
    const at = words.findIndex(word => !word.quoted && START_PROCESS.has(word.text.toLowerCase()))
    const isCommand = at === 0 || (at > 0 && /^\/\/?c$/i.test(words[at - 1].text))

    return isCommand && !words.slice(at).some(word => !word.quoted && /^(-wa(i|it)?(:(?!\$false).*)?|\/\/?wait)$/i.test(word.text))
  })
}

function scanScript(command: string, shell: Shell): Scan {
  const scan: Scan = { text: command, shell, segments: [], heredocs: [], unbalanced: false, isDetached: false, depth: 0 }
  scanCommands(scan, 0, '')

  return scan
}

function classifyScript(command: string, shell: Shell, isCalled: boolean): Kind {
  const scan = scanScript(command, shell)
  if (isCalled && scan.segments[0]) scan.segments[0].called = true
  const kinds = scan.segments.map(({ words, called }) => classifyWords(words, shell, called))
  if (scan.unbalanced || /scriptblock\]::create/i.test(command)) kinds.push('normal')
  const isRecursive = scan.segments.some(({ words }) => words.some(word => !word.quoted && /^-r(ec[a-z]*)?(:(?!\$false).*)?$/i.test(word.text)))
  if (shell === 'powershell' && isRecursive && scan.segments.some(({ words }) => CHANGES.has(words[0]?.text.toLowerCase() ?? ''))) kinds.push('normal')

  return heaviest(kinds)
}
