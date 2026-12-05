import { useLayoutEffect, useMemo, useRef } from 'react';
import { getSessionIdentity } from '../stand';

export default function useActionScope() {
  const identity = useRef(getSessionIdentity());
  const open = useRef(true);
  const pending = useRef(false);
  useLayoutEffect(() => {
    open.current = true;
    return () => { open.current = false; };
  }, []);
  return useMemo(() => {
    const current = () => open.current && identity.current === getSessionIdentity();
    return {
      current,
      begin() {
        if (!current() || pending.current) return false;
        pending.current = true;
        return true;
      },
      end() { pending.current = false; },
      close() { open.current = false; },
      pending: () => pending.current,
    };
  }, []);
}
