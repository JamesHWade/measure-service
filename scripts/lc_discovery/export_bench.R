# Calibrate the scouting runs at the measured hold-up time for the bench search.
#
#   Rscript export_bench.R CASES_DIR HOLD_UP HOLD_UP_SE OUTPUT.json
#
# Run it from this folder. CASES_DIR/sample7c is a prepare_bench.R folder. The
# search needs a nominal clock and alternatives, so this also uses hold-up times
# two standard errors either side, each with its own fitted dwell time.
source("bench_model.R")
source("describe_fit.R")
args <- commandArgs(trailingOnly = TRUE)
hold_up <- as.numeric(args[[2]])
error <- as.numeric(args[[3]])

models <- lapply(hold_up + c(0, -2, 2) * error, function(value) {
  clock <- bench_clock(file.path(args[[1]], "sample7c"), value, error)
  print(clock$clock)
  list(
    hold_up = value,
    dwell = bench_dwell(clock),
    fits = unname(lapply(clock$fits, describe_fit))
  )
})
jsonlite::write_json(
  list(
    measure_version = as.character(packageVersion("measure")),
    law = "quadratic/1",
    loss = "minutes",
    width_model = "constant-plates/1",
    cases = list(sample7c = models)
  ),
  args[[4]],
  auto_unbox = TRUE,
  digits = NA,
  null = "null"
)
