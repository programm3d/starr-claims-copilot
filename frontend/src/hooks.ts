import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

/** Loads a path and loads it again every `seconds`, or never again when that is null. */
export function useLoad<T>(path: string, seconds: (data: T | null) => number | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  const reload = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const found = await api<T>("GET", path);
      // A slow answer must not replace a newer one.
      if (mine !== latest.current) return;
      setData(found);
      setError(null);
    } catch (problem) {
      if (mine === latest.current) setError((problem as Error).message);
    }
  }, [path]);

  useEffect(() => {
    // The old list stays until the new one is here, so the screen does not flicker while typing.
    void reload();
    return () => {
      latest.current++;
    };
  }, [reload]);

  const wait = seconds(data);
  useEffect(() => {
    if (wait === null) return;
    const timer = setInterval(() => {
      if (!document.hidden) void reload();
    }, wait * 1000);
    return () => clearInterval(timer);
  }, [reload, wait]);

  return { data, error, reload };
}

/** Runs something on a click: one at a time, with its error kept for the screen. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const run = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    try {
      await work();
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return { busy, problem, run, setProblem };
}

export function navigate(path: string) {
  history.pushState(null, "", path);
  dispatchEvent(new PopStateEvent("popstate"));
}

export function usePath(): string {
  const [path, setPath] = useState(location.pathname);
  useEffect(() => {
    const update = () => setPath(location.pathname);
    addEventListener("popstate", update);
    return () => removeEventListener("popstate", update);
  }, []);
  return path;
}

/** Single keys, ignored while someone is typing or holds a modifier. */
export function useKeys(keys: Record<string, () => void>) {
  const current = useRef(keys);
  current.current = keys;
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      const typing = (event.target as HTMLElement).closest?.("input, textarea, select, dialog");
      if (typing || event.ctrlKey || event.metaKey || event.altKey) return;
      const action = current.current[event.key.toLowerCase()];
      if (!action) return;
      event.preventDefault();
      action();
    };
    addEventListener("keydown", press);
    return () => removeEventListener("keydown", press);
  }, []);
}
