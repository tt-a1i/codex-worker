import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';

const root = path.resolve(import.meta.dirname, '..');
const skillPath = path.join(root, 'SKILL.md');
const content = fs.readFileSync(skillPath, 'utf8');

function resolvePython() {
  const candidates = process.platform === 'win32' ? ['python', 'py'] : ['python3', 'python'];
  for (const bin of candidates) {
    try {
      const args = bin === 'py' ? ['-3', '--version'] : ['--version'];
      execFileSync(bin, args, { stdio: 'ignore' });
      return { bin, prefix: bin === 'py' ? ['-3'] : [] };
    } catch {
      // try next candidate
    }
  }
  throw new Error('Python 3.9+ is required to validate scripts/run_worker.py');
}

test('SKILL.md has valid frontmatter with matching name and description', () => {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n/.exec(content);
  assert.ok(match, 'SKILL.md must begin with YAML frontmatter');
  const frontmatter = match[1];
  assert.match(frontmatter, /^name:\s*codex-worker$/m);
  assert.match(frontmatter, /^description:/m);
});

test('SKILL.md contains no machine-specific paths, secrets, or benchmark residue', () => {
  assert.doesNotMatch(content, /\/Users\/[a-zA-Z0-9._-]+\//);
  assert.doesNotMatch(content, /[A-Za-z]:\\Users\\[a-zA-Z0-9._-]+\\/);
  assert.doesNotMatch(content, /sk-[a-zA-Z0-9]{20,}/);
  assert.doesNotMatch(content, /ponytail|test-value|大师赛|bohr\//i);
});

test('SKILL.md documents cross-platform runner, Windows PowerShell, and main-session guardrails', () => {
  assert.ok(fs.existsSync(path.join(root, 'scripts', 'run_worker.py')), 'scripts/run_worker.py must exist');
  assert.match(content, /scripts[\\/]run_worker\.py/);
  assert.match(content, /status --json/);
  assert.match(content, /AGENT_WORKER_HOST/);
  assert.match(content, /--prompt-file/);
  assert.match(content, /--review --base/);
  assert.match(content, /--resume/);
  assert.match(content, /handoff -d/);
});

test('README files and LICENSE exist and cross-link cleanly', () => {
  for (const file of ['README.md', 'README.en.md', 'LICENSE']) {
    assert.ok(fs.existsSync(path.join(root, file)), `${file} must exist`);
  }
  assert.match(fs.readFileSync(path.join(root, 'README.md'), 'utf8'), /README\.en\.md/);
  assert.match(fs.readFileSync(path.join(root, 'README.en.md'), 'utf8'), /README\.md/);
});

test('Python runner compiles and passes unit test suite', { timeout: 180_000 }, () => {
  const { bin, prefix } = resolvePython();
  execFileSync(bin, [...prefix, '-m', 'py_compile', 'scripts/run_worker.py', 'tests/test_run_worker.py'], {
    cwd: root,
    stdio: 'pipe',
  });
  execFileSync(bin, [...prefix, '-m', 'unittest', 'discover', '-s', 'tests', '-v'], {
    cwd: root,
    stdio: 'pipe',
  });
});
