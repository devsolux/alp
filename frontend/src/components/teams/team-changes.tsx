import {
  createTeam,
  previewCreateTeam,
  previewTeamStatus,
  previewTeamUpdate,
  setTeamStatus,
  updateTeam,
  type CreateTeamInput,
  type Team,
  type TeamPlan,
  type TeamStatus,
  type TeamUpdate,
} from '@/lib/api';
import type { Locale, Translate } from '@/lib/locale';
import { teamErrorMessage } from '@/lib/teams';
import type { PlannedChange } from '@/components/agents/PlanReview';
import { TeamPlanView } from './TeamParts';

// ---------------------------------------------------------------------------
// Team changes, reviewed before they apply
// ---------------------------------------------------------------------------
//
// Each change asks the server for its plan (`dry_run`) against the revision
// the person saw, shows it, and applies it with the plan's revision. A team
// changed elsewhere meanwhile fails with 409 `revision_conflict`: the review
// reloads it and offers to review the change again.

function common(t: Translate, locale: Locale): Pick<PlannedChange<TeamPlan>, 'renderPlan' | 'conflictMessage' | 'errorMessage'> {
  return {
    renderPlan: (plan) => <TeamPlanView plan={plan} />,
    conflictMessage: t('This team was changed elsewhere, for example in chat or another window. ALP loaded the latest version. Review the change again before you apply it.'),
    errorMessage: (error) => teamErrorMessage(error, t, locale),
  };
}

export function createTeamChange(input: CreateTeamInput, t: Translate, locale: Locale): PlannedChange<TeamPlan> {
  return {
    title: t('Create “{1}”?', { 1: input.name }),
    description: t('Check who takes part in a run and what each agent can reach before you create the team.'),
    applyLabel: t('Create Team'),
    revision: null,
    preview: () => previewCreateTeam(input),
    apply: () => createTeam(input),
    ...common(t, locale),
  };
}

export function editTeamChange(team: Pick<Team, 'id' | 'name' | 'revision'>, update: TeamUpdate, t: Translate, locale: Locale): PlannedChange<TeamPlan> {
  return {
    title: t('Save changes to “{1}”?', { 1: team.name }),
    description: t('Check what changes and what a run can reach before you save.'),
    applyLabel: t('Save Changes'),
    revision: team.revision,
    preview: (revision) => previewTeamUpdate(team.id, update, revision),
    apply: (plan) => updateTeam(team.id, update, plan.expected_revision),
    ...common(t, locale),
  };
}

/** Pausing, resuming or archiving. Archiving is permanent, so it is destructive and Cancel has focus. */
export function teamStatusChange(team: Pick<Team, 'id' | 'name' | 'revision'>, status: TeamStatus, t: Translate, locale: Locale): PlannedChange<TeamPlan> {
  const text = status === 'archived'
    ? {
      title: t('Archive “{1}”?', { 1: team.name }),
      description: t('Archiving is permanent. The team stops running, its schedule stops, and links from other teams to it are removed. Its run history stays on this computer.'),
      applyLabel: t('Archive Team'),
      destructive: true,
    }
    : status === 'paused'
      ? {
        title: t('Pause “{1}”?', { 1: team.name }),
        description: t('A paused team doesn’t run, and its schedule waits. A run already going hands out no new tasks.'),
        applyLabel: t('Pause Team'),
      }
      : {
        title: t('Resume “{1}”?', { 1: team.name }),
        description: t('The team can run again, and its schedule starts again.'),
        applyLabel: t('Resume Team'),
      };
  return {
    ...text,
    revision: team.revision,
    preview: (revision) => previewTeamStatus(team.id, status, revision),
    apply: (plan) => setTeamStatus(team.id, status, plan.expected_revision),
    ...common(t, locale),
  };
}
