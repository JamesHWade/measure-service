# Fit the study's search models with the public measure API and write JSON.
#
#   Rscript export_models.R CASES_DIR OUTPUT.json [case ...]
#
# CASES_DIR holds one folder per case with methods.csv and peaks.csv. measure
# owns the calibration. This script only moves its results into the study.
suppressMessages({
  library(measure)
  library(dplyr)
})
args <- commandArgs(trailingOnly = TRUE)
folder <- args[[1]]
output <- args[[2]]
cases <- if (length(args) > 2) args[-(1:2)] else sort(list.files(folder))
cores <- as.integer(Sys.getenv("LC_STUDY_WORKERS", "8"))
clocks <- data.frame(
  hold_up = c(0.50, 0.45, 0.55, 0.60, 0.65),
  dwell = c(1.00, 1.05, 0.95, 0.90, 0.85)
)

make_method <- function(x, clock) {
  measure_retention_method(
    measure_gradient_program(
      data.frame(time = x$time, A = 1 - x$B, B = x$B, flow_rate = x$flow_rate),
      instrument_id = "study-system",
      column_id = "study-column",
      method_id = x$run_id[1],
      method_revision = "study-v1"
    ),
    "B",
    "water-ACN-0.1%FA",
    hold_up_time = clock$hold_up,
    dwell_time = clock$dwell,
    assume_constant_temperature = TRUE
  )
}

fit_one <- function(x, methods) {
  retention <- measure_retention_fit(
    x,
    methods[x$run_id],
    model = "quadratic",
    loss = "minutes"
  )
  width <- measure_retention_width_fit(retention)
  floor <- tryCatch(
    measure_retention_width_fit(retention, width_model = "variance-floor"),
    error = function(e) NULL
  )
  list(
    analyte_id = retention$analyte_id,
    theta = unname(retention$coefficients[c("ln_k0", "slope", "curvature")]),
    covariance = unname(retention$covariance),
    sigma_min = retention$sigma,
    support = retention$support,
    plates = width$effective_plates,
    log_width_sigma = width$sigma,
    width_support = width$support,
    floor_plates = if (is.null(floor)) NA else floor$effective_plates,
    floor_fwhm = if (is.null(floor)) NA else floor$floor_fwhm,
    observed = sum(retention$runs$used)
  )
}

fit_case <- function(case) {
  knots <- read.csv(file.path(folder, case, "methods.csv"))
  knots <- filter(knots, split == "train")
  peaks <- read.csv(file.path(folder, case, "peaks.csv"), na.strings = "")
  runs <- peaks |>
    filter(run_id %in% knots$run_id) |>
    mutate(
      method_id = run_id,
      method_revision = "study-v1",
      assignment_revision = "study-v1",
      time_unit = "min",
      source_id = paste0(case, "/", run_id),
      feature_id = as.character(feature_id)
    )
  lapply(seq_len(nrow(clocks)), function(i) {
    methods <- lapply(split(knots, knots$run_id), make_method, clocks[i, ])
    fits <- lapply(split(runs, runs$analyte_id), function(x) {
      tryCatch(fit_one(x, methods), error = function(e) {
        list(analyte_id = x$analyte_id[1], error = conditionMessage(e))
      })
    })
    list(
      hold_up = clocks$hold_up[i],
      dwell = clocks$dwell[i],
      fits = unname(fits)
    )
  })
}

result <- list(
  measure_version = as.character(packageVersion("measure")),
  law = "quadratic/1",
  loss = "minutes",
  width_model = "constant-plates/1",
  cases = setNames(parallel::mclapply(cases, fit_case, mc.cores = cores), cases)
)
jsonlite::write_json(
  result,
  output,
  auto_unbox = TRUE,
  digits = NA,
  null = "null"
)
