import { describe, expect, test } from 'claude-code/testing'

import { classify } from './classify'
import type { Kind, Shell } from './classify'

const CASES: [Shell, Kind, string[]][] = [
  [
    'bash',
    'light',
    [
      'ls -la',
      'git status && git diff',
      'cat package.json | grep vite',
      'grep "a|npm test" x.txt 2>&1 | head',
      'taskkill /PID 12 /F',
      'taskkill.exe /F /PID 12',
      'kill -9 $(lsof -ti:3000)',
      'docker stop web',
      'find . -name "vite.config.ts"',
      'sed -n 1,5p make.log',
      'df -h',
      'git -C app status',
      'git --no-pager log',
      'git ls-files',
      '# list files\nls -la',
      "ps aux | grep node | awk '{print $2}' | xargs kill",
      'for f in *.txt; do cat "$f"; done',
      'node --version',
      'cat train_log.txt && git add train.py',
      'echo ${HOME} $((1 + 2))',
      'echo done &> make.log',
      'command -v npm',
      'docker compose down',
      'kill $(pgrep node)',
      'npx kill-port 3000',
      '/usr/bin/ls -la',
      "cat <<'EOF'\n$(npm ci)\nEOF",
      'cat <<EOF\nhello $((1 + 2))\nEOF\nls',
    ],
  ],
  [
    'powershell',
    'light',
    [
      'Get-Process node | Where-Object { $_.CPU -gt 50 } | Stop-Process',
      "Get-Process | Sort-Object CPU -Descending | Select-Object -First 5 Name,@{n='MB';e={[int]($_.WS/1MB)}}",
      '$p = Get-Process node; $p.Count',
      "$x = @'\nnpm ci\n'@\nWrite-Output $x",
      'foreach ($p in Get-Process) { $p.Kill() }',
      '<# npm ci #> Get-Date',
      'ls && $p.Count',
      'ls || $p.Count',
      'net stop Spooler',
      'wsl --shutdown',
      '$a, $b = Get-Date',
    ],
  ],
  [
    'bash',
    'heavy',
    [
      'npm run build',
      'cd app && npx tsc --noEmit',
      './gradlew assemble',
      'python -m pytest -q',
      'bash -c "npm ci"',
      'echo $(cargo build)',
      'docker compose up -d',
      'echo "a\\"b" && npm run build && echo "c"',
      "ls # what's here\nnpm ci # that's it",
      'NODE_ENV=production npm run build',
      'python train_model.py',
      'find . -name x -exec make {} \\;',
      '( cd app; npm ci )',
      '{ npm ci; }',
      'echo "`npm ci`"',
      'sudo env A=1 timeout 60 npm ci',
      'ls | xargs -n 1 ffmpeg -i',
      'for f in $(npm test); do echo $f; done',
      'if true; then make; fi',
      'cat <<-EOF\n\thello\n\tEOF\nmake',
      'cat <<EOF\nresult: $(npm ci) done\nEOF',
      'cat <<EOF\nresult: `npm ci`\nEOF',
      'find . -ok make {} \\;',
      'python -W ignore -m pytest',
      'python3.11 -m pytest',
      'yarn',
      'yarn jest',
      'yarn --cwd app jest',
    ],
  ],
  [
    'powershell',
    'heavy',
    [
      'Write-Output (npm run build)',
      '& "C:\\tools\\ffmpeg.exe" -i a.mp4 b.mp4',
      '$out = npm test 2>&1',
      '$out=npm test',
      '7z a out.7z dir',
      'cmd /c npm run build',
      'cmd /c "C:\\tools\\ffmpeg.exe" -i a.mp4',
      '$out = & "C:\\tools\\ffmpeg.exe" -i a.mp4 b.mp4',
      '$out=& "C:\\tools\\ffmpeg.exe" -i a.mp4',
      'if ($true) { npm ci }',
      'npm `\n  ci',
      '$x, $y = npm ci',
      'Start-Process npm ci',
      'Start-Process -nnw npm test',
      'Start-Process -Verbose npm test',
      'Start-Process -Verb RunAs npm test',
      'Start-Process -NoNew npm test',
      'Start-Process -Wai -Pass npm test',
      `Start-Process powershell -ArgumentList '-Command "npm test"'`,
      `Start-Process powershell -ArgumentList '-NoProfile -Command "& {npm test}"'`,
      `Start-Process pwsh -Args '-Command','npm test' -NoNewWindow`,
      'Start-Process -ArgumentList "test" -FilePath npm',
      'Start-Process -FilePath:npm -ArgumentList:build',
      'Start-Process npm -ArgumentList "run","build" -Wait',
      'start -WindowStyle Hidden npm test',
    ],
  ],
  [
    'bash',
    'normal',
    [
      'python script.py',
      'node server.js',
      'git commit -m "make the header smaller"',
      "cat > a.sh <<'EOF'\nnpm run build\nEOF\npython a.py",
      'echo $(python x.py)',
      'ls "unclosed',
      "echo 'unclosed",
      'echo $(ls',
      'sed -i s/a/b/ x.txt',
      'find . -name x -delete',
      'git push',
      './get-deps.sh',
      './scripts/format-all.sh',
      './select-model.sh --train',
      './test',
      "awk 'BEGIN{system(\"make\")}'",
    ],
  ],
  ['powershell', 'normal', ['wsl docker build -t app .', 'Start-Process -Wait', '.\\Get-Dependencies.ps1', '[Diagnostics.Process]::Start("ffmpeg", "-i a")', '& $exe --go', '$r = & $exe --go', 'python script.py']],
]

describe('classify', () => {
  for (const [shell, kind, commands] of CASES) {
    test(`${shell} commands classed ${kind}`, () => {
      const got = commands.map(command => `${command} -> ${classify(command, shell)}`)

      expect(got).toEqual(commands.map(command => `${command} -> ${kind}`))
    })
  }

  test('broken input never throws', () => {
    const broken = [')', '}', '$(', '`', '<<EOF', '<<', '\\', '&', '| |', '('.repeat(5000), '${', '"$(', '@"\n', 'constructor', '__proto__', 'toString x']

    for (const command of broken) {
      for (const shell of ['bash', 'powershell'] as const) {
        expect(['light', 'normal', 'heavy']).toContain(classify(command, shell))
      }
    }
  })
})
