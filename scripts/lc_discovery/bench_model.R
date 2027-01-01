# Scouting runs, programs and clock for the bench scripts. The case folder has
# methods.csv and peaks.csv, as prepare_bench.R writes them. `measure` owns the
# calculations.
suppressMessages({
  library(measure)
  library(dplyr)
})

bench_method <- function(time, B, flow, id, hold_up, dwell = 1) {
  measure_retention_method(
    measure_gradient_program(
      data.frame(time = time, A = 1 - B, B = B, flow_rate = flow),
      instrument_id = "bench-system",
      column_id = "bench-column",
      method_id = id,
      method_revision = "bench-v1"
    ),
    "B",
    "water-ACN-0.1%FA",
    hold_up_time = hold_up,
    dwell_time = dwell,
    assume_constant_temperature = TRUE
  )
}

# Hold-up time is measured. Dwell time and retention are fitted together.
bench_clock <- function(folder, hold_up, hold_up_se) {
  knots <- read.csv(file.path(folder, "methods.csv")) |>
    filter(split == "train")
  runs <- read.csv(file.path(folder, "peaks.csv"), na.strings = "") |>
    filter(run_id %in% knots$run_id) |>
    mutate(
      method_id = run_id,
      method_revision = "bench-v1",
      assignment_revision = "bench-v1",
      time_unit = "min",
      source_id = run_id,
      feature_id = as.character(feature_id)
    )
  scouting <- lapply(split(knots, knots$run_id), function(x) {
    bench_method(x$time, x$B, x$flow_rate, x$run_id[1], hold_up)
  })
  measure_retention_clock_fit(
    runs,
    scouting,
    estimate = "dwell_time",
    held_std_error = hold_up_se,
    model = "quadratic"
  )
}

bench_dwell <- function(clock) {
  clock$clock$estimate[clock$clock$term == "dwell_time"]
}
