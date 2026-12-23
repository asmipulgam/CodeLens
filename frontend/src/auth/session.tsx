import { useQuery } from '@tanstack/react-query';
import { ShieldAlert } from 'lucide-react';
import { createContext, useContext, type ReactNode } from 'react';
import { fetchSession } from '@/api/endpoints';
import { qk } from '@/api/queryKeys';
import type { Permissions, Session } from '@/api/types';
import { Button } from '@/components/ui/button';
import { EmptyState, PageLoader } from '@/components/ui/misc';

const SessionContext = createContext<Session | null>(null);

/**
 * Loads who CodeLens is acting as (there is no sign-in: everyone is the same built-in user) and makes
 * it available to the pages below.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const { data: session, isPending, isError, refetch } = useQuery({
    queryKey: qk.session,
    queryFn: fetchSession,
    staleTime: 5 * 60_000,
    retry: 1,
  });

  if (isPending) return <PageLoader label="Loading CodeLens" />;
  if (isError) {
    return (
      <EmptyState
        className="h-full"
        icon={<ShieldAlert />}
        title="Can't reach CodeLens"
        description="Check your connection or VPN and try again."
        action={<Button onClick={() => refetch()}>Try again</Button>}
      />
    );
  }
  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error('useSession must be used inside SessionProvider');
  return session;
}

export function usePermissions(): Permissions {
  return useSession().user.permissions;
}

/** Hides a route from users without the permission. The backend still enforces it on every call. */
export function RequirePermission({ permission, children }: { permission: keyof Permissions; children: ReactNode }) {
  const permissions = usePermissions();
  if (!permissions[permission]) {
    return (
      <EmptyState
        className="h-full"
        icon={<ShieldAlert />}
        title="You don't have access to this page"
        description="Ask your CodeLens administrator if you think you should."
      />
    );
  }
  return <>{children}</>;
}
