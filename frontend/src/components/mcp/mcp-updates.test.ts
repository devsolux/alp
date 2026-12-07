import { describe, expect, it, vi } from 'vitest';
import { ApiError, type McpServer, type McpUpdateCheck } from '@/lib/api';
import { translator } from '@/lib/locale';
import { apiErrorMessage } from './mcp-ui';
import {
  majorUpdateCopy,
  packageUpdateFor,
  packageUpdateOffer,
  requestPackageUpdate,
  runPackageUpdate,
  runUpdateCheck,
  summaryAnnouncement,
  updateCommand,
  updateSummary,
  withoutPackage,
  withPackageUpdated,
  type McpUpdateFlow,
} from './mcp-updates';
import { configServer, packageUpdate, stdioServer, updateCheck } from './test-fixtures';

const en = translator('en');

/** Settles every pending promise callback, including a re-check started without await. */
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

describe('matching check results to servers', () => {
  it('matches by source and id, so a config key never hits a managed server', () => {
    const check = updateCheck({
      servers: [packageUpdate(), packageUpdate({ source: 'config', id: 'config-1', name: 'Calendar' })],
    });
    expect(packageUpdateFor(check, stdioServer())?.name).toBe('Files');
    expect(packageUpdateFor(check, configServer())?.name).toBe('Calendar');
    expect(packageUpdateFor(check, configServer({ id: 'files' }))).toBeUndefined();
    expect(packageUpdateFor(null, stdioServer())).toBeUndefined();
  });
});

describe('what a row offers', () => {
  it('offers managed servers an update here, and asks before a major one', () => {
    expect(packageUpdateOffer(packageUpdate())).toEqual({ kind: 'update', version: '2.4.3', current: '2.4.1', major: false });
    expect(packageUpdateOffer(packageUpdate({ status: 'major_update', latest: '3.0.0' }))).toMatchObject({
      kind: 'update',
      version: '3.0.0',
      major: true,
    });
  });

  it('gives config servers the command instead of a button', () => {
    const offer = packageUpdateOffer(packageUpdate({ source: 'config', id: 'config-1', name: 'Calendar' }));
    expect(offer).toEqual({ kind: 'command', version: '2.4.3', current: '2.4.1', major: false, command: 'alp add --update Calendar' });
  });

  it('adds --major to the command for a major update', () => {
    // Without the flag, alp add --update stays in the pinned major line.
    const offer = packageUpdateOffer(
      packageUpdate({ source: 'config', id: 'config-1', name: 'Calendar', status: 'major_update', latest: '3.0.0' }),
    );
    expect(offer).toEqual({ kind: 'command', version: '3.0.0', current: '2.4.1', major: true, command: 'alp add --update Calendar --major' });
    expect(updateCommand('My Files', { major: true })).toBe("alp add --update 'My Files' --major");
  });

  it('quotes a name the shell would split', () => {
    expect(updateCommand('my-files_2')).toBe('alp add --update my-files_2');
    expect(updateCommand('My Files')).toBe("alp add --update 'My Files'");
    expect(updateCommand("Bob's $HOME")).toBe(`alp add --update 'Bob'\\''s $HOME'`);
  });

  it('describes the other states', () => {
    expect(packageUpdateOffer(packageUpdate({ status: 'up_to_date', latest: '2.4.1' }))).toEqual({ kind: 'up_to_date', current: '2.4.1' });
    expect(packageUpdateOffer(packageUpdate({ status: 'unpinned', current: null }))).toEqual({ kind: 'unpinned' });
    expect(packageUpdateOffer(packageUpdate({ status: 'error', latest: null, error: 'registry unreachable' }))).toEqual({
      kind: 'error',
      message: 'registry unreachable',
    });
  });

  it('can’t offer an update without a version', () => {
    expect(packageUpdateOffer(packageUpdate({ latest: null }))).toEqual({ kind: 'error', message: null });
  });
});

describe('changing the results', () => {
  it('marks an updated row up to date at the new version and revision', () => {
    const check = updateCheck({ servers: [packageUpdate(), packageUpdate({ id: 'other', name: 'Other' })] });
    const next = withPackageUpdated(check, packageUpdate(), '2.4.3', 4);
    expect(next.servers[0]).toMatchObject({ status: 'up_to_date', current: '2.4.3', latest: '2.4.3', revision: 4 });
    expect(next.servers[1]).toBe(check.servers[1]);
    expect(check.servers[0].status).toBe('update_available');
  });

  it('drops a server whose result went stale', () => {
    const check = updateCheck();
    expect(withoutPackage(check, stdioServer())?.servers).toEqual([]);
    expect(withoutPackage(check, configServer())).toBe(check);
    expect(withoutPackage(null, stdioServer())).toBeNull();
  });
});

describe('the summary', () => {
  const statuses = updateCheck({
    auto_update: false,
    min_age_days: 7,
    servers: [
      packageUpdate(),
      packageUpdate({ id: 'fetch', status: 'major_update', latest: '3.0.0' }),
      packageUpdate({ id: 'git', status: 'up_to_date' }),
      packageUpdate({ id: 'mem', status: 'unpinned', current: null }),
      packageUpdate({ id: 'broken', status: 'error', latest: null, error: 'registry unreachable' }),
    ],
  });

  it('counts updates and failures, and says when and how ALP updates', () => {
    const summary = updateSummary(statuses, 'en', en);
    const time = new Intl.DateTimeFormat('en', { hour: 'numeric', minute: '2-digit' }).format(new Date(statuses.checked_at));
    expect(summary).toEqual({
      headline: '2 updates available',
      failures: 'Couldn’t check 1 package.',
      checkedAt: `Checked at ${time}`,
      automatic: 'Automatic updates are off.',
      minAge: 'ALP offers only releases that are at least 7 days old.',
    });
    expect(summaryAnnouncement(summary)).toBe('2 updates available. Couldn’t check 1 package.');
  });

  it('says when everything is current', () => {
    const current = updateCheck({ auto_update: true, min_age_days: 0, servers: [packageUpdate({ status: 'up_to_date' })] });
    expect(updateSummary(current, 'en', en)).toMatchObject({
      headline: 'All MCP packages are up to date',
      failures: null,
      automatic: 'Automatic updates are on.',
      minAge: null,
    });
  });

  it('doesn’t call failed checks up to date', () => {
    const failed = updateCheck({ servers: [packageUpdate({ status: 'error', latest: null })] });
    expect(updateSummary(failed, 'en', en).headline).toBe('No updates found');
  });

  it('says when no server runs a package', () => {
    expect(updateSummary(updateCheck({ servers: [] }), 'en', en).headline).toBe('No MCP server runs an npm or PyPI package');
  });

  it('leaves out a time it can’t read', () => {
    expect(updateSummary(updateCheck({ checked_at: 'soon' }), 'en', en).checkedAt).toBeNull();
  });

  it('is translated', () => {
    const summary = updateSummary(statuses, 'de', translator('de'));
    expect(summary.headline).toBe('2 Updates verfügbar');
    expect(summary.automatic).toBe('Automatische Updates sind deaktiviert.');
    expect(summary.minAge).toBe('ALP bietet nur Versionen an, die mindestens 7 Tage alt sind.');
  });
});

it('warns that a major version may change the server', () => {
  expect(majorUpdateCopy(stdioServer(), '3.0.0', en)).toEqual({
    title: 'Update Files to 3.0.0?',
    description: 'Version 3.0.0 is a new major version. It may change the server’s tools or options.',
    confirmLabel: 'Update to 3.0.0',
  });
});

// ---------------------------------------------------------------------------
// The flows, with the page's state kept in plain variables
// ---------------------------------------------------------------------------

function harness(initial: McpUpdateCheck | null = updateCheck()) {
  const state = { check: initial, checking: false, servers: [stdioServer()] as McpServer[], updating: new Set<string>() };
  const flow = {
    t: en,
    locale: 'en',
    checkUpdates: vi.fn<McpUpdateFlow['checkUpdates']>(),
    updatePackage: vi.fn<McpUpdateFlow['updatePackage']>(),
    setChecking: vi.fn((checking: boolean) => {
      state.checking = checking;
    }),
    setCheck: vi.fn((next: (current: McpUpdateCheck | null) => McpUpdateCheck | null) => {
      state.check = next(state.check);
    }),
    setUpdating: vi.fn((id: string, updating: boolean) => {
      if (updating) state.updating.add(id);
      else state.updating.delete(id);
    }),
    replaceServer: vi.fn((server: McpServer) => {
      state.servers = state.servers.map((item) => (item.id === server.id ? server : item));
    }),
    announce: vi.fn<McpUpdateFlow['announce']>(),
    succeeded: vi.fn<McpUpdateFlow['succeeded']>(),
    failed: vi.fn<McpUpdateFlow['failed']>(),
    confirmMajor: vi.fn<McpUpdateFlow['confirmMajor']>(),
  } satisfies McpUpdateFlow;
  return { state, flow };
}

describe('checking for updates', () => {
  it('shows the result and announces the summary', async () => {
    const { state, flow } = harness(null);
    const result = updateCheck({ servers: [packageUpdate(), packageUpdate({ id: 'git', status: 'up_to_date' })] });
    flow.checkUpdates.mockResolvedValue(result);

    await expect(runUpdateCheck(flow)).resolves.toBe(result);
    expect(flow.checkUpdates).toHaveBeenCalledOnce();
    expect(state.check).toBe(result);
    expect(flow.setChecking.mock.calls).toEqual([[true], [false]]);
    expect(flow.announce.mock.calls).toEqual([['Checking MCP packages for updates…'], ['1 update available.']]);
  });

  it('keeps the last result and reports a failed check', async () => {
    const { state, flow } = harness();
    const before = state.check;
    const error = new ApiError('MCP server management is disabled', { status: 403, code: 'management_disabled' });
    flow.checkUpdates.mockRejectedValue(error);

    await expect(runUpdateCheck(flow)).resolves.toBeNull();
    expect(flow.failed).toHaveBeenCalledWith('Couldn’t check for updates', error);
    expect(state.check).toBe(before);
    expect(state.checking).toBe(false);
    expect(flow.announce).toHaveBeenLastCalledWith('');
  });
});

describe('updating a package', () => {
  it('pins the offered version, replaces the server and marks the row up to date', async () => {
    const { state, flow } = harness();
    const updated = stdioServer({ revision: 4, args: ['-y', '@modelcontextprotocol/server-filesystem@2.4.3', '/Users/me/notes'] });
    flow.updatePackage.mockResolvedValue(updated);

    await runPackageUpdate({ server: stdioServer(), entry: packageUpdate() }, flow);

    expect(flow.updatePackage).toHaveBeenCalledWith('files', '2.4.3', 3);
    expect(state.servers).toEqual([updated]);
    expect(state.check?.servers[0]).toMatchObject({ status: 'up_to_date', current: '2.4.3', revision: 4 });
    expect(flow.succeeded).toHaveBeenCalledWith('Updated Files to 2.4.3');
    expect(flow.setUpdating.mock.calls).toEqual([['files', true], ['files', false]]);
    expect(flow.announce).toHaveBeenCalledWith('Updating Files to 2.4.3…');
    expect(flow.failed).not.toHaveBeenCalled();
    expect(flow.checkUpdates).not.toHaveBeenCalled();
  });

  it('sends the revision from the check, not the newer one in the list', async () => {
    const { flow } = harness();
    flow.updatePackage.mockResolvedValue(stdioServer());

    await runPackageUpdate({ server: stdioServer({ revision: 9 }), entry: packageUpdate({ revision: 3 }) }, flow);
    expect(flow.updatePackage).toHaveBeenCalledWith('files', '2.4.3', 3);
  });

  it('shows a 409, keeps the row and checks again so the offer matches the server', async () => {
    const { state, flow } = harness();
    const conflict = new ApiError('The MCP server was changed elsewhere; reload and try again', {
      status: 409,
      code: 'revision_conflict',
    });
    flow.updatePackage.mockRejectedValue(conflict);
    const fresh = updateCheck({ servers: [packageUpdate({ revision: 5 })] });
    flow.checkUpdates.mockResolvedValue(fresh);

    await runPackageUpdate({ server: stdioServer(), entry: packageUpdate() }, flow);

    expect(flow.failed).toHaveBeenCalledWith('Couldn’t update Files', conflict);
    // The page shows the error as it does for every MCP error: the translated reason.
    expect(apiErrorMessage(conflict, en)).toBe('This server was changed elsewhere. Review the latest version, then try again.');
    expect(flow.replaceServer).not.toHaveBeenCalled();
    expect(flow.succeeded).not.toHaveBeenCalled();
    expect(state.check?.servers[0]).toMatchObject({ status: 'update_available', latest: '2.4.3' });
    expect(state.updating.size).toBe(0);

    await settle();
    expect(flow.checkUpdates).toHaveBeenCalledOnce();
    expect(state.check).toBe(fresh);
    expect(state.check?.servers[0]).toMatchObject({ status: 'update_available', revision: 5 });
  });

  it('shows other failures without checking again', async () => {
    const { state, flow } = harness();
    const invalid = new ApiError('2.4.3 is not a release of this package', { status: 422, code: 'invalid' });
    flow.updatePackage.mockRejectedValue(invalid);

    await runPackageUpdate({ server: stdioServer(), entry: packageUpdate() }, flow);
    await settle();

    expect(flow.failed).toHaveBeenCalledWith('Couldn’t update Files', invalid);
    expect(apiErrorMessage(invalid, en)).toBe('2.4.3 is not a release of this package');
    expect(state.check?.servers[0].status).toBe('update_available');
    expect(flow.checkUpdates).not.toHaveBeenCalled();
  });

  it('never sends an update for a config server', async () => {
    const { flow } = harness();
    await runPackageUpdate({ server: configServer(), entry: packageUpdate({ source: 'config', id: 'config-1' }) }, flow);
    expect(flow.updatePackage).not.toHaveBeenCalled();
  });
});

describe('asking before a major update', () => {
  it('opens the confirmation and sends nothing yet', async () => {
    const { flow } = harness();
    const target = { server: stdioServer(), entry: packageUpdate({ status: 'major_update', latest: '3.0.0' }) };

    await requestPackageUpdate(target, flow);
    expect(flow.confirmMajor).toHaveBeenCalledWith(target);
    expect(flow.updatePackage).not.toHaveBeenCalled();
  });

  it('updates a minor release at once', async () => {
    const { flow } = harness();
    flow.updatePackage.mockResolvedValue(stdioServer());

    await requestPackageUpdate({ server: stdioServer(), entry: packageUpdate() }, flow);
    expect(flow.confirmMajor).not.toHaveBeenCalled();
    expect(flow.updatePackage).toHaveBeenCalledOnce();
  });
});
