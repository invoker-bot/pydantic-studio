import {
  createContext,
  useContext,
  useState,
  useSyncExternalStore,
  type ReactElement,
  type ReactNode,
} from "react";

type Operation<T> = () => Promise<T>;

interface OperationCoordinatorActions {
  enqueueMutation<T>(operation: Operation<T>): Promise<T>;
  enqueueSubmit<T>(operation: Operation<T>): Promise<T>;
  enqueueTerminal<T>(operation: Operation<T>): Promise<T>;
}

interface OperationCoordinatorStore extends OperationCoordinatorActions {
  getPending(): boolean;
  subscribe(listener: () => void): () => void;
}

interface MutationFailure {
  reason: unknown;
}

function createOperationCoordinator(): OperationCoordinatorStore {
  let tail: Promise<void> = Promise.resolve();
  let pending = 0;
  let mutationFailure: MutationFailure | null = null;
  const listeners = new Set<() => void>();

  function updatePending(delta: number): void {
    const wasPending = pending > 0;
    pending += delta;
    if (wasPending !== (pending > 0)) {
      listeners.forEach((listener) => listener());
    }
  }

  function enqueue<T>(operation: Operation<T>): Promise<T> {
    updatePending(1);
    const result = tail.then(operation);
    tail = result.then(
      () => undefined,
      () => undefined,
    );
    return result.finally(() => updatePending(-1));
  }

  function enqueueMutation<T>(operation: Operation<T>): Promise<T> {
    return enqueue(async () => {
      try {
        const value = await operation();
        mutationFailure = null;
        return value;
      } catch (reason) {
        mutationFailure = { reason };
        throw reason;
      }
    });
  }

  function enqueueSubmit<T>(operation: Operation<T>): Promise<T> {
    return enqueue(async () => {
      if (mutationFailure !== null) {
        const failure = mutationFailure;
        mutationFailure = null;
        throw failure.reason;
      }
      return operation();
    });
  }

  function enqueueTerminal<T>(operation: Operation<T>): Promise<T> {
    return enqueue(operation);
  }

  return {
    enqueueMutation,
    enqueueSubmit,
    enqueueTerminal,
    getPending: () => pending > 0,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

const OperationCoordinatorContext =
  createContext<OperationCoordinatorStore | null>(null);

function useOperationCoordinatorStore(): OperationCoordinatorStore {
  const coordinator = useContext(OperationCoordinatorContext);
  if (coordinator === null) {
    throw new Error("OperationCoordinatorProvider is missing");
  }
  return coordinator;
}

export function OperationCoordinatorProvider({
  children,
}: {
  children: ReactNode;
}): ReactElement {
  const [coordinator] = useState(createOperationCoordinator);
  return (
    <OperationCoordinatorContext.Provider value={coordinator}>
      {children}
    </OperationCoordinatorContext.Provider>
  );
}

export function useOperationCoordinator(): OperationCoordinatorActions {
  return useOperationCoordinatorStore();
}

export function useOperationPending(): boolean {
  const coordinator = useOperationCoordinatorStore();
  return useSyncExternalStore(
    coordinator.subscribe,
    coordinator.getPending,
    coordinator.getPending,
  );
}
