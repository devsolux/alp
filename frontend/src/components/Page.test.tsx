import { renderToStaticMarkup } from 'react-dom/server';
import { Users } from 'lucide-react';
import { describe, expect, it } from 'vitest';
import { BackButton, EmptyState, Page, Toolbar } from './Page';

describe('Toolbar', () => {
  it('names the view in one main heading, before its actions', () => {
    const html = renderToStaticMarkup(<Toolbar title="Agents"><button type="button">New Agent</button></Toolbar>);

    expect(html.match(/<h1\b/g)).toHaveLength(1);
    expect(html).toMatch(/<h1[^>]*>Agents<\/h1>/);
    expect(html.indexOf('New Agent')).toBeGreaterThan(html.indexOf('</h1>'));
  });

  it('keeps the corners free for the approvals bell and the sidebar button', () => {
    const header = renderToStaticMarkup(<Toolbar title="Agents" />).match(/<header class="([^"]*)"/)?.[1] ?? '';

    expect(header).toContain('pe-14');
    expect(header).toContain('group-data-[sidebar=hidden]/app:ps-14');
  });
});

describe('Page', () => {
  it('scrolls a focused control clear of the toolbar', () => {
    const html = renderToStaticMarkup(<Page title="Skills" description="What agents can do.">list</Page>);

    expect(html).toMatch(/^<div class="[^"]*scroll-pt-16[^"]*"/);
    expect(html).toContain('What agents can do.');
  });

  it('puts the way back before the title', () => {
    const html = renderToStaticMarkup(
      <Page title="Repo Reviewer" leading={<BackButton label="Back to Agents" onClick={() => {}} />}>detail</Page>,
    );

    expect(html).toMatch(/<button[^>]*aria-label="Back to Agents"/);
    expect(html.indexOf('Back to Agents')).toBeLessThan(html.indexOf('<h1'));
  });
});

describe('EmptyState', () => {
  it('says what belongs here and offers the next step', () => {
    const html = renderToStaticMarkup(
      <EmptyState icon={Users} title="No teams yet" description="Give a team one task."><button type="button">Create Team</button></EmptyState>,
    );

    expect(html).toMatch(/<h2[^>]*>No teams yet<\/h2>/);
    expect(html).toMatch(/<span aria-hidden="true"[^>]*><svg/);
    expect(html.indexOf('Create Team')).toBeGreaterThan(html.indexOf('Give a team one task.'));
  });
});
