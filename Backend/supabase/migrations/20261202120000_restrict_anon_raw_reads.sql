-- restrict_anon_raw_reads
-- Defense-in-depth hardening from the 2026-12-01 pentest. Optional (anonymous READ is accepted by
-- the team as long as writes stay blocked, which they do); this just stops a keyless caller from
-- pulling raw GPS rows directly, while the aggregated map keeps working.
--
-- The app reads the map ONLY through public.road_quality_snapped() and public.events_in_area()
-- (MapScreen.kt); the direct raw-table read methods are dead code. But those two functions are
-- `security invoker`, and the app calls them WITHOUT signing in first (a fresh install viewing the
-- map before recording -> role `anon`), so `anon` currently needs table-level SELECT just for the
-- functions to run. So to drop anon's direct SELECT without breaking the public map, the two
-- functions first become `security definer` (they then read the tables as their owner; the caller
-- no longer needs table SELECT). Output is identical -- RLS is `using (true)`, so invoker and
-- definer see the same rows. Both functions keep `set search_path = ''` and schema-qualify
-- everything, and neither builds dynamic SQL, which is what makes security definer safe here.
--
-- `authenticated` KEEPS its SELECT on purpose, so this does not break uploads:
--   * the segments/events INSERT policies subquery public.trips (needs SELECT on trips);
--   * the app's upserts return representation (RETURNING), which needs SELECT on the written cols.
-- So a signed-in client can still read raw rows; anonymous sign-up is open, so this is hardening,
-- not a hard privacy boundary. vehicles stays readable by anon (non-sensitive reference data).

-- 1. Map functions read the location tables on the caller's behalf.
alter function public.road_quality_snapped(
    double precision, double precision, double precision, double precision,
    boolean, text, double precision, bigint, bigint
) security definer;

alter function public.events_in_area(
    double precision, double precision, double precision, double precision,
    boolean, text, bigint, bigint
) security definer;

-- 2. A keyless (anon) request can no longer pull raw GPS rows directly; it still gets the
--    aggregated map through the two functions above.
revoke select on public.trips, public.segments, public.events from anon;
