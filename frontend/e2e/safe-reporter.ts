import type {
  FullResult,
  FullConfig,
  Reporter,
  TestCase,
  TestResult,
  Suite,
} from '@playwright/test/reporter';
import { safeMeasurements } from './data-metrics';
import { safeClaimMetrics } from './claim-metrics';

// Never print failure errors, DOM, locators, request bodies or credentials.
export default class SafeReporter implements Reporter {
  private expected = 0;
  private completed = 0;
  private incomplete = false;
  onBegin(_config: FullConfig, suite: Suite) {
    this.expected = suite.allTests().length;
  }
  onTestEnd(test: TestCase, result: TestResult) {
    this.completed += 1;
    if (result.status !== 'passed') this.incomplete = true;
    const id = /^B\d{2}-[A-Z]+/.exec(test.title)?.[0] ?? 'UNCLASSIFIED';
    const stage = test.annotations.find(
      (item) => item.type === 'phase',
    )?.description;
    const phase = [
      'http-shared-baseline',
      'http-shared-interruption',
      'http-shared-consumed',
      'http-shared-recovery-login',
      'http-shared-recovery-logout',
      'http-shared-storage',
      'appliance-setup',
      'appliance-login',
      'appliance-protocol',
      'task-setup',
      'task-ui-unknown-create',
      'task-multitoken',
      'task-late-and-isolation',
      'task-epoch-and-recovery',
      'task-secrets-and-logout',
      'presence-create',
      'presence-scopes',
      'presence-observe',
      'presence-offline',
      'presence-lifecycle',
      'presence-authority',
      'presence-cleanup',
      'device-create',
      'device-rename',
      'device-tokens',
      'device-authority',
      'device-isolation',
      'device-disable',
      'device-replacement',
      'device-cleanup',
      'claim-login',
      'claim-setup',
      'claim-first',
      'claim-report',
      'claim-second',
      'claim-list',
      'data-type-picker',
      'data-definition-assistant',
      'claim-type-picker',
      'data-list-filters',
      'publication-list-filters',
      'claim-list-filters',
      'data-statistics',
      'publication-statistics',
      'claim-statistics',
      'claim-publication',
      'claim-loss',
      'claim-original',
      'claim-late',
      'claim-scopes',
      'claim-replacement',
      'claim-logout',
      'claim-capacity-setup',
      'claim-capacity',
      'claim-capacity-logout',
      'data-login',
      'data-type',
      'data-submit',
      'data-duplicate',
      'data-reconcile',
      'data-concurrent',
      'data-measurements',
      'data-payload',
      'data-hide',
      'data-list',
      'data-status',
      'matrix-login',
      'matrix-setup',
      'matrix-closed',
      'matrix-open',
      'matrix-guest',
      'matrix-list',
      'matrix-logout',
      'data-navigation',
      'data-matrix-setup',
      'data-machine',
      'data-member',
      'data-admin',
      'data-admin-submit',
      'data-admin-scope',
      'data-admin-proof',
      'data-admin-foreign',
      'data-admin-own',
      'data-role-change',
      'data-late',
      'data-pause',
      'data-logout',
      'cookie-create',
      'cookie-prepare',
      'cookie-window',
      'cookie-login',
      'cookie-old-request',
      'cookie-new-login',
      'cookie-late-delivery',
      'cookie-lost-resume',
      'cookie-explicit-recovery',
      'cookie-cleanup',
      'routes-window',
      'routes-login',
      'routes-empty-validation',
      'routes-empty-focus',
      'routes-direct',
      'routes-pagination',
      'routes-recovery',
      'routes-keyboard',
      'routes-empty',
      'routes-logout',
      'late-write-login',
      'late-write-submit',
      'late-write-remote-logout',
      'late-write-new-login',
      'late-write-release',
      'late-write-reconcile',
      'rate-window',
      'logout-login',
      'logout-hold-read',
      'logout-unknown',
      'logout-new-login',
      'logout-late-error',
      'expiry-login',
      'expiry-window',
      'expiry-reread',
      'expiry-near-refresh',
      'whole-login',
      'whole-loss',
      'whole-recover',
      'whole-revoke',
      'expiry-denied',
      'expiry-recover',
      'password-login',
      'password-create',
      'password-reset',
      'password-recover',
      'password-logout',
      'limit-denial',
      'limit-window',
      'limit-recover',
      'outage-redis-down',
      'outage-redis-up',
      'outage-postgres-down',
      'outage-postgres-up',
      'outage-logout',
      'outage-layout',
      'refresh-loss-login',
      'refresh-loss-body',
      'refresh-loss-recover',
      'cross-site',
      'cross-preflight',
      'write-login',
      'write-before',
      'write-lost',
      'write-nonjson',
      'write-incomplete',
      'write-lost-revoke',
      'write-replacement',
      'write-logout',
      'role-create',
      'role-reduce',
      'role-denied-submit',
      'role-in-page-reread',
      'role-reload',
      'role-logout',
      'authority-create',
      'authority-hold-read',
      'authority-disable',
      'authority-enable',
      'authority-release-old',
      'authority-logout',
      'tabs-login',
      'tabs-sequential',
      'tabs-race',
      'tabs-invalidated',
      'tabs-recovery',
      'tabs-logout-refresh-race',
      'tabs-new-login-after-race',
      'prelogin-cookie',
      'refresh-cookie',
      'origin-denial',
      'origin-missing',
      'origin-wrong',
      'csrf-denial',
      'cookie-only-denial',
      'current-session-denial',
      'security-logout',
      'startup',
      'last-admin',
      'privileged-target',
      'privileged-grant',
      'own-other-session',
      'grant-admin',
      'admin-bounds',
      'reset-password',
      'other-session',
      'convert-machine',
      'convert-human',
      'create-machine',
      'delegated-denial',
      'reauthenticate',
      'machine-token',
      'disable-machine',
      'enable-machine',
      'audit-read',
      'create-user',
      'temporary-scope',
      'change-password',
      'user-scope',
      'issue-token',
      'revoke-token',
      'revoke-session',
      'login',
      'cookie',
      'refresh',
      'logout',
      'reload-after-logout',
    ].includes(stage ?? '')
      ? stage
      : 'unclassified';
    const failure = result.errors[0];
    const applianceStatus = test.annotations.find(
      (item) => item.type === 'appliance-http-status',
    )?.description;
    const raw = `${failure?.message ?? ''} ${failure?.stack ?? ''}`;
    const location =
      /(?:definition-assistant\.ts|(?:port-only|setup|tasks|presence|devices|claims|data|management|security|authority|concurrency|identity|resilience|outages|password-delivery|rate-limit|reauth-expiry|logout-race|response-race|routes|cookie-order)\.spec\.ts):(\d+)/.exec(
        raw,
      );
    const diagnostic =
      result.status === 'passed'
        ? undefined
        : {
            kind: raw.includes('strict mode violation')
              ? 'locator-ambiguity'
              : /[Tt]imeout|[Tt]imed out/.test(raw)
                ? 'timeout'
                : /net::ERR|ECONNREFUSED|ECONNRESET|EAI_AGAIN|ENOTFOUND|socket hang up/.test(
                      raw,
                    )
                  ? 'network'
                  : 'assertion',
            line: location ? Number(location[1]) : 0,
            ...((id === 'B24-AUTO' || id === 'B18-PUBLIC') &&
            /^[1-5][0-9]{2}$/.test(applianceStatus ?? '')
              ? { httpStatus: Number(applianceStatus) }
              : {}),
          };
    console.log(
      JSON.stringify({ case: id, status: result.status, phase, diagnostic }),
    );
    if (id === 'B17-DATA' && result.status === 'passed') {
      const annotation = test.annotations.find(
        (item) => item.type === 'data-measurements',
      );
      // The current data suite takes no latency measurements; when a run does
      // attach them they are still validated before being printed.
      if (!annotation) return;
      const rows = safeMeasurements(annotation?.description ?? '');
      if (!rows) {
        this.incomplete = true;
        console.log('Data measurements invalid; details suppressed.');
      } else {
        for (const row of rows)
          console.log(JSON.stringify({ data_measurement: row }));
      }
    }
    if (id === 'B20-CAPACITY' && result.status === 'passed') {
      const annotation = test.annotations.find(
        (item) => item.type === 'claim-measurements',
      );
      const measured = safeClaimMetrics(annotation?.description ?? '');
      if (!measured) {
        this.incomplete = true;
        console.log('Claims measurements invalid; details suppressed.');
      } else console.log(JSON.stringify({ claim_measurement: measured }));
    }
  }
  onError() {
    console.log('Browser execution error; sensitive details suppressed.');
  }
  async onEnd(result: FullResult) {
    const status =
      this.expected === 0 || this.completed !== this.expected || this.incomplete
        ? 'failed'
        : result.status;
    console.log(
      JSON.stringify({ browser_acceptance: status, executed: this.completed }),
    );
    return { status };
  }
}
