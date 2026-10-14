import { useEffect } from 'react';
import { useApplication } from '@/app/context';
import { profileBoundary, type Profile } from '@/features/auth/profile';
export function useDataBoundary(profile: Profile) {
  const { queries } = useApplication();
  const authority = profileBoundary(profile);
  useEffect(() => {
    const predicate = (query: { queryKey: readonly unknown[] }) =>
      query.queryKey[0] === 'data' && query.queryKey[1] !== authority;
    void queries.cancelQueries({ predicate });
    queries.removeQueries({ predicate });
  }, [authority, queries]);
  return authority;
}
