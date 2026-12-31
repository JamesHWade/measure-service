# Re-evaluate programs with the public measure API, outside the search code.
#
#   Rscript recheck.R CASES_DIR PROGRAMS.csv SPACE.json OUTPUT.csv
#
# PROGRAMS.csv has one row per knot: case, program_id, time, B. measure refits
# the calibration, predicts every peak and applies its own feasibility check.
suppressMessages({
  library(measure)
  library(dplyr)
})
args <- commandArgs(trailingOnly = TRUE)
folder <- args[[1]]
programs <- read.csv(args[[2]], colClasses = c(program_id = "character"))
space_spec <- jsonlite::read_json(args[[3]], simplifyVector = TRUE)
output <- args[[4]]

gradient <- function(x, id, overhead = list()) {
  do.call(
    measure_gradient_program,
    c(
      list(
        data.frame(
          time = x$time,
          A = 1 - x$B,
          B = x$B,
          flow_rate = x$flow_rate
        ),
        instrument_id = "study-system",
        column_id = "study-column",
        method_id = id,
        method_revision = "study-v1"
      ),
      overhead
    )
  )
}
as_method <- function(program) {
  measure_retention_method(
    program,
    "B",
    "water-ACN-0.1%FA",
    hold_up_time = space_spec$hold_up_min,
    dwell_time = space_spec$dwell_min,
    assume_constant_temperature = TRUE
  )
}
bounds <- space_spec$fraction
space <- measure_method_space(
  list(A = rev(1 - bounds), B = bounds),
  runtime_bounds = space_spec$runtime_min,
  segment_duration_bounds = c(
    space_spec$min_segment_min,
    space_spec$runtime_min[2]
  ),
  n_segments = c(1L, 6L),
  flow_bounds = rep(space_spec$flow_ml_min, 2),
  max_gradient_slope = space_spec$max_slope_per_min,
  overheads = list(
    post_flush_time = space_spec$flush_min,
    equilibration_time = space_spec$equilibration_min
  ),
  space_revision = space_spec$revision
)

check_case <- function(case) {
  knots <- read.csv(file.path(folder, case, "methods.csv")) |>
    filter(split == "train")
  methods <- lapply(split(knots, knots$run_id), function(x) {
    as_method(gradient(x, x$run_id[1]))
  })
  runs <- read.csv(file.path(folder, case, "peaks.csv"), na.strings = "") |>
    filter(run_id %in% knots$run_id) |>
    mutate(
      method_id = run_id,
      method_revision = "study-v1",
      assignment_revision = "study-v1",
      time_unit = "min",
      source_id = paste0(case, "/", run_id),
      feature_id = as.character(feature_id)
    )
  fits <- lapply(split(runs, runs$analyte_id), function(x) {
    measure_retention_width_fit(measure_retention_fit(
      x,
      methods[x$run_id],
      model = "quadratic",
      loss = "minutes"
    ))
  })
  todo <- filter(programs, .data$case == .env$case)
  lapply(split(todo, todo$program_id), function(x) {
    x$flow_rate <- space_spec$flow_ml_min
    id <- x$program_id[1]
    overhead <- list(
      post_flush_time = space_spec$flush_min,
      equilibration_time = space_spec$equilibration_min
    )
    result <- measure_predict_separation(
      fits,
      as_method(gradient(x, paste0("candidate-", id))),
      names(fits),
      min_resolution = space_spec$min_resolution
    )
    program <- gradient(x, paste0("candidate-", id), overhead)
    review <- measure_method_feasibility(program, space)
    resources <- tidy(program, "resources")
    peaks <- result$peaks
    tibble(
      case = case,
      program_id = id,
      analyte_id = peaks$analyte_id,
      status = peaks$status,
      time_min = peaks$retention_time,
      fwhm_min = peaks$fwhm_min,
      extrapolated = peaks$extrapolated,
      outside_hull = peaks$outside_hull,
      width_extrapolated = peaks$width_extrapolated,
      increasing_k = peaks$increasing_k,
      critical_resolution = result$summary$critical_resolution,
      feasible = review$feasible,
      violations = paste(tidy(review)$constraint, collapse = ";"),
      instrument_min = resources$total_instrument_time,
      solvent_ml = resources$total_solvent_volume
    )
  }) |>
    bind_rows()
}
cores <- as.integer(Sys.getenv("LC_STUDY_WORKERS", "8"))
result <- parallel::mclapply(
  unique(programs$case),
  check_case,
  mc.cores = cores
)
failed <- vapply(result, inherits, logical(1), "try-error")
if (any(failed)) {
  stop(paste(unlist(result[failed]), collapse = "\n"))
}
write.csv(bind_rows(result), output, row.names = FALSE, na = "")
