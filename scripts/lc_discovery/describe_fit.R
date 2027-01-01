# One calibrated compound in the form the search reads. export_models.R and
# export_bench.R share it.
describe_fit <- function(retention) {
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
