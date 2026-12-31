// SPDX-License-Identifier: AGPL-3.0-or-later
// Guard for the Playwright suites that decide, edit and discard records (the walkthrough and the fresh-run specs): they
// may only run against a throwaway Compose project, never the live stack. A project name alone is not enough, because
// the live UI's port is configurable (VI_PORT_UI): the URL's port must be one that the named project's `ui` container
// publishes, which `docker ps` reads from the Compose labels.
import { execFileSync } from 'node:child_process'

const LIVE_PORTS = new Set(['8080', ''])

/** Host ports in a `docker ps --format '{{.Ports}}'` value, e.g. `127.0.0.1:20080->8080/tcp, [::1]:20080->8080/tcp`. */
export function publishedHostPorts(ports: string): Set<string> {
  const found = new Set<string>()
  for (const m of ports.matchAll(/:(\d+)->\d+\/tcp/g)) found.add(m[1])
  return found
}

function uiPortsOf(project: string): Set<string> {
  const out = execFileSync(
    'docker',
    [
      'ps',
      '--filter',
      `label=com.docker.compose.project=${project}`,
      '--filter',
      'label=com.docker.compose.service=ui',
      '--format',
      '{{.Ports}}',
    ],
    { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
  )
  return publishedHostPorts(out)
}

/**
 * Throws unless `stack` is a throwaway project name and `baseURL` is served by that project's `ui` container.
 * `lookup` is injectable for tests.
 */
export function assertThrowawayTarget(
  stack: string,
  baseURL: string,
  how: string,
  lookup: (project: string) => Set<string> = uiPortsOf,
): void {
  if (stack === '' || stack === 'voiceintake' || stack.startsWith('voiceintake_')) {
    throw new Error(`these specs decide and edit real records: ${how}; never against the live stack`)
  }
  let port: string
  try {
    port = new URL(baseURL).port
  } catch {
    throw new Error(`refusing E2E_BASE_URL '${baseURL}': not a URL`)
  }
  if (LIVE_PORTS.has(port)) {
    throw new Error(`refusing E2E_BASE_URL '${baseURL}': that is the live stack's address, not a throwaway stack's`)
  }
  let ports: Set<string>
  try {
    ports = lookup(stack)
  } catch (err) {
    throw new Error(`cannot confirm that '${baseURL}' belongs to project '${stack}' (docker ps failed: ${String(err)})`)
  }
  if (!ports.has(port)) {
    const seen = ports.size ? [...ports].sort().join(', ') : 'none'
    throw new Error(
      `refusing E2E_BASE_URL '${baseURL}': port ${port} is not published by the ui container of project '${stack}' ` +
        `(its ports: ${seen}), so it may be the live stack`,
    )
  }
}
