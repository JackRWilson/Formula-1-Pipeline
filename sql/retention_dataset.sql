-- One row per driver per Grand Prix or sprint, for src/f1/retention/data.py
select
    race.season_year as year,
    race.round,
    result.session_type,
    result.driver_id,
    driver.first_name as first,
    driver.last_name as last,
    driver.date_of_birth,
    constructor.constructor_name as team,
    result.starting_position,
    result.finish_position,
    result.points::float as points
from formula_one.race_result as result
join formula_one.race as race using (race_id)
join formula_one.season as season using (season_year)
join formula_one.driver as driver using (driver_id)
join formula_one.constructor as constructor using (constructor_id)
where season.is_complete
order by year, round, session_type, finish_position
