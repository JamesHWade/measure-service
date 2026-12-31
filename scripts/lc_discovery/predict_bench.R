# Predict the bench programs from scouting runs with the public measure API.
#
#   Rscript predict_bench.R CASE_FOLDER HOLD_UP HOLD_UP_SE PROTOCOL OUTPUT
#
# Run it from this folder. HOLD_UP and its standard error are in minutes.
source("bench_model.R")
args <- commandArgs(trailingOnly = TRUE)
hold_up <- as.numeric(args[[2]])
clock <- bench_clock(args[[1]], hold_up, as.numeric(args[[3]]))
protocol <- jsonlite::read_json(args[[4]], simplifyVector = TRUE)

programs <- lapply(names(protocol$programs), function(id) {
  x <- protocol$programs[[id]]
  bench_method(
    x$time,
    x$B,
    protocol$pump$flow_ml_min,
    id,
    hold_up,
    bench_dwell(clock)
  )
})
prediction <- measure_separation_probability(
  lapply(clock$fits, measure_retention_width_fit),
  programs,
  names(clock$fits),
  seed = protocol$design$seed,
  min_resolution = protocol$rule$min_resolution,
  draws = 2000,
  clock = clock
)

save <- function(x, name, ...) {
  x |>
    select(program = method_id, ...) |>
    mutate(across(where(is.double), \(v) round(v, 4))) |>
    write.csv(file.path(args[[5]], name), row.names = FALSE, na = "")
}
save(
  prediction$summary,
  "predicted-resolution.csv",
  probability,
  nominal_resolution,
  resolution_q05,
  resolution_median,
  resolution_q95,
  extrapolated_share
)
save(
  prediction$peaks,
  "predicted-peaks.csv",
  analyte_id,
  retention_time,
  fwhm_min,
  time_q05,
  time_q95,
  extrapolated_share
)
print(clock$clock)
