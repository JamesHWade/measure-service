# Write the archived Sample7C scouting data in the study's case layout.
#
#   Rscript prepare_anchor.R CASES_DIR
#
# Source: MoSeS scouting data packaged with measure (CC BY 4.0, Zenodo
# 22109729). No value is changed. This joins widths to peaks and drops
# columns that the study does not read.
suppressMessages({
  library(measure)
  library(dplyr)
})
folder <- file.path(commandArgs(trailingOnly = TRUE)[[1]], "sample7c")
source_file <- function(name) {
  system.file("extdata", "lc-scouting", name, package = "measure")
}
dir.create(folder, recursive = TRUE, showWarnings = FALSE)

read.csv(source_file("methods.csv"), colClasses = "character") |>
  select(run_id, split, time, B, flow_rate) |>
  write.csv(
    file.path(folder, "methods.csv"),
    row.names = FALSE,
    quote = FALSE
  )

widths <- read.csv(source_file("widths.csv"), colClasses = "character") |>
  select(run_id, analyte_id, fwhm_min)
read.csv(source_file("peaks.csv"), colClasses = "character") |>
  left_join(widths, by = c("run_id", "analyte_id")) |>
  select(run_id, analyte_id, status, location, feature_id, fwhm_min) |>
  write.csv(file.path(folder, "peaks.csv"), row.names = FALSE)
