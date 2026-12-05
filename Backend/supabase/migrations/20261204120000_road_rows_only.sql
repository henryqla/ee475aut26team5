-- road_rows_only
-- The road-quality map shows only ROAD rows (segments the matcher placed on an OSM road). CELL
-- rows (unmatched segments, drawn with the grid-cell method) are gone: in practice they were GPS
-- errors near buildings and slow parking-lot driving, drawn as disconnected straight pieces. The
-- team decided the map is cleaner without them.
--
-- - public.road_quality_snapped: same parameters and result columns (kind stays, always 'ROAD';
--   oneway / lanes_dir / road_name were already nullable), but returns roads.snapped_pieces only.
--   The tile-edge rule is unchanged: half-open box, a ROAD row comes from the tile holding the
--   middle of its line. It stays `security definer`, as restrict_anon_raw_reads made it
--   (create or replace would otherwise reset it to invoker).
-- - roads.fallback_cells is dropped: nothing else calls it.
-- - roads.rough_25mph: anon / authenticated only had execute for fallback_cells; the only other
--   caller is roads.rebuild_trip (security definer), so it's revoked.
-- Raw data is untouched: segments, roads.segment_matches and roads.drive_pieces stay as they are.
-- events_in_area is unchanged (off-road pothole / speed bump pins stay).
--
-- Trade-off (accepted): a trip shows on the map only after it's matched, normally seconds after
-- the app sets end_time, at most ~30 min (backup timer) if end_time never arrives. If the
-- matcher is down, new trips don't show until it's back.
--
-- Signature and result columns are unchanged, so create or replace keeps the grants.

create or replace function public.road_quality_snapped(
    south        double precision,
    west         double precision,
    north        double precision,
    east         double precision,
    include_fake boolean          default false,
    vehicle_id   text             default null,
    piece_m      double precision default 15,
    since_ms     bigint           default null,   -- only trips with start_time >= since_ms
    until_ms     bigint           default null    -- only trips with start_time <  until_ms
)
returns table (
    piece_id    text,               -- stable id; also the sort order (for paging past 1000 rows)
    kind        text,               -- always ROAD (snapped to a road); kept for the app's row model
    path        jsonb,              -- [[lat, lon], ...] in the direction of travel
    lat         double precision,   -- middle of the piece
    lon         double precision,
    heading_deg real,               -- direction of travel, start to end, 0 to <360
    length_m    real,               -- length of the line
    roughness   real,               -- g, age-weighted median over drives of rms_z x scale_factor
    drives      integer,            -- drives that contributed
    weight      real,               -- sum of the drives' age weights (1 = one drive from today)
    last_t      bigint,             -- epoch ms of the newest drive
    oneway      boolean,            -- one-way road (draw without a side offset)
    lanes_dir   integer,            -- lanes in this direction of travel (1 to 8), may be null
    road_name   text                -- OSM name, may be null
)
language sql
stable
security definer
set search_path = ''
as $$
    select r.piece_id, 'ROAD'::text, r.path, r.lat, r.lon, r.heading_deg, r.length_m,
           r.roughness, r.drives, r.weight, r.last_t, r.oneway, r.lanes_dir, r.road_name
    from roads.snapped_pieces(south, west, north, east,
                              coalesce(road_quality_snapped.include_fake, false),
                              road_quality_snapped.vehicle_id,
                              road_quality_snapped.piece_m,
                              road_quality_snapped.since_ms,
                              road_quality_snapped.until_ms) r
    order by r.piece_id;
$$;

drop function roads.fallback_cells(double precision, double precision, double precision, double precision, boolean, text, double precision, bigint, bigint);

revoke execute on function roads.rough_25mph(real, real) from anon, authenticated;

notify pgrst, 'reload schema';
