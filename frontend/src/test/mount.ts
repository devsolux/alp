import * as React from 'react';
import { isValidElement, type ReactElement, type ReactNode } from 'react';

type Props = Record<string, any>;
type Element = ReactElement<Props>;
type Effect = { deps?: readonly unknown[]; cleanup?: void | (() => void) };

// React reads its hooks from here. The tests have no DOM, so no renderer that runs effects.
const internals = (React as unknown as Record<string, { H: unknown }>)
  .__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;

const changed = (before: readonly unknown[] | undefined, after: readonly unknown[] | undefined) =>
  !before || !after || after.some((value, index) => !Object.is(value, before[index]));

/** Every element in `node`, also those passed in props such as `actions`. */
function* elementsIn(node: unknown): Generator<Element> {
  if (Array.isArray(node)) {
    for (const item of node) yield* elementsIn(item);
  } else if (isValidElement<Props>(node)) {
    yield node;
    for (const value of Object.values(node.props)) yield* elementsIn(value);
  }
}

/** The text in `node`, without what its child components would add. */
export function textIn(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textIn).join('');
  return isValidElement<Props>(node) ? textIn(node.props.children) : '';
}

/**
 * Runs one component with working state and effects. Static markup shows only a first
 * render, so a test that presses a button or waits for a request mounts the component
 * here, calls the handlers it finds, and looks again: every look renders the current state.
 * Child components stay elements. Mount the one that holds the state under test.
 */
export function mount(element: Element) {
  const slots: any[] = [];
  const effects = new Set<Effect>();

  function render(): ReactNode {
    let cursor = 0;
    const due: (() => void)[] = [];
    const slot = <T,>(create: () => T): T => {
      const index = cursor++;
      if (!(index in slots)) slots[index] = create();
      return slots[index];
    };
    const useReducer = (reduce: (state: any, action: any) => any, initial: any, init?: (value: any) => any) => {
      const state = slot(() => {
        const own = {
          value: init ? init(initial) : initial,
          dispatch: (action: unknown) => { own.value = reduce(own.value, action); },
        };
        return own;
      });
      return [state.value, state.dispatch];
    };
    const useMemo = <T,>(create: () => T, deps?: readonly unknown[]): T => {
      const memo = slot<{ value?: T; deps?: readonly unknown[] }>(() => ({}));
      if (changed(memo.deps, deps)) Object.assign(memo, { value: create(), deps });
      return memo.value as T;
    };
    const useEffect = (run: () => void | (() => void), deps?: readonly unknown[]) => {
      const effect = slot<Effect>(() => ({}));
      if (!changed(effect.deps, deps)) return;
      effect.deps = deps;
      due.push(() => {
        effect.cleanup?.();
        effect.cleanup = run();
        effects.add(effect);
      });
    };
    const outer = internals.H;
    internals.H = {
      useReducer,
      useState: (initial: unknown) => useReducer(
        (state, action) => (typeof action === 'function' ? action(state) : action),
        initial,
        (value) => (typeof value === 'function' ? value() : value),
      ),
      useRef: (initial: unknown) => slot(() => ({ current: initial })),
      useMemo,
      useCallback: (callback: unknown, deps?: readonly unknown[]) => useMemo(() => callback, deps),
      useEffect,
      useLayoutEffect: useEffect,
      useId: () => slot(() => `id-${slots.length}`),
      useContext: (context: { _currentValue: unknown }) => context._currentValue,
      useSyncExternalStore: (_subscribe: unknown, getSnapshot: () => unknown) => getSnapshot(),
      useDebugValue: () => {},
    };
    let tree: ReactNode;
    try {
      tree = (element.type as (props: Props) => ReactNode)(element.props);
    } finally {
      internals.H = outer;
    }
    due.forEach((run) => run());
    return tree;
  }

  const findAll = (matches: (element: Element) => boolean) => [...elementsIn(render())].filter(matches);
  /** The first element that `matches`. `what` names it when there is none. */
  const find = (what: string, matches: (element: Element) => boolean): Element => {
    const [found] = findAll(matches);
    if (!found) throw new Error(`Not rendered: ${what}`);
    return found;
  };
  render();

  return {
    /** The component's output for its current state. */
    render,
    find,
    /** The element of a host tag or of the component with this name. */
    get: (name: string) => find(name, ({ type }) => type === name || (type as { name?: string }).name === name),
    has: (name: string) => findAll(({ type }) => type === name || (type as { name?: string }).name === name).length > 0,
    /** Presses the control with this name. */
    press: (name: string) =>
      find(`a control “${name}”`, ({ props }) => (
        !!props.onClick && (props['aria-label'] ?? textIn(props.children).trim()) === name
      )).props.onClick(),
    unmount: () => effects.forEach((effect) => effect.cleanup?.()),
  };
}
