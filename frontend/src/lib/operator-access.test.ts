import { describe, expect, it } from 'vitest';
import { ApiError } from '@/lib/api';
import { operatorRefusal } from './operator-access';

describe('operatorRefusal', () => {
  it('tells a missing session from a server without operator sessions', () => {
    expect(operatorRefusal(new ApiError('x', { status: 401, code: 'operator_required' }))).toBe('signed-out');
    expect(operatorRefusal(new ApiError('x', { status: 403, code: 'operator_unavailable' }))).toBe('unavailable');
  });

  it('ignores every other error', () => {
    expect(operatorRefusal(new ApiError('Invalid API key', { status: 401 }))).toBeNull();
    expect(operatorRefusal(new ApiError('x', { status: 409, code: 'revision_conflict' }))).toBeNull();
    expect(operatorRefusal(new Error('operator_required'))).toBeNull();
    expect(operatorRefusal(null)).toBeNull();
  });
});
