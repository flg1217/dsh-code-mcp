#!/usr/bin/env node
/** Build @flg1217/dsh-code-mcp: tsc for host code + copy the browser bundle. */
import { execFileSync } from 'node:child_process'
import { copyFileSync, mkdirSync, rmSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = dirname(fileURLToPath(import.meta.url))
const pkg = join(root, '..')
const outDir = join(pkg, 'lib')
const srcDir = join(pkg, 'src')

console.log('build: cleaning lib/')
rmSync(outDir, { recursive: true, force: true })
mkdirSync(outDir, { recursive: true })

console.log('build: tsc (src/*.ts → lib/)')
execFileSync(process.execPath, [join(pkg, 'node_modules', 'typescript', 'bin', 'tsc'),
  '-p', join(pkg, 'tsconfig.json')], { stdio: 'inherit' })

console.log('build: copy client bundle (src/client/index.js → lib/client.js)')
copyFileSync(join(srcDir, 'client', 'index.js'), join(outDir, 'client.js'))
mkdirSync(join(outDir, 'types', 'client'), { recursive: true })
copyFileSync(join(srcDir, 'client', 'index.js'), join(outDir, 'types', 'client', 'index.d.ts'))
