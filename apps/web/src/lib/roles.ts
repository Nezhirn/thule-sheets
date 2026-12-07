import { useQuery } from '@tanstack/react-query';

import { api, type Role } from '../api/client';

const RANK: Record<Role, number> = { viewer: 1, editor: 2, owner: 3 };

/** Same rule as the API's ROLE_RANK check. */
export function hasRole(role: Role | null | undefined, minimum: Role): boolean {
  return !!role && RANK[role] >= RANK[minimum];
}

/**
 * The current user's role in each workspace. Some actions are checked against the
 * workspace, not the workbook: a workbook shared with you as editor still cannot be
 * deleted unless you are an editor of its workspace.
 */
export function useWorkspaceRole(): (workspaceId: string | null | undefined) => Role | null {
  const workspaces = useQuery({ queryKey: ['workspaces'], queryFn: api.workspaces });
  return (workspaceId) => workspaces.data?.find((w) => w.id === workspaceId)?.role ?? null;
}
