# Write the archived scouting data with the unnamed early peak as a compound.
#
#   Rscript prepare_bench.R CASE_FOLDER [short]
#
# The study assumed that this peak stays at 0.92 min. In the archive it moves
# with the starting solvent, so the bench programs treat it as one more compound
# to calibrate. It is the only unnamed peak between 0.85 and 0.98 min in runs
# that start below 23.6% acetonitrile. It has no confirmed identity.
#
# "short" keeps the ten scouting runs that start below 23.6% and every third run
# of the rest. That is the 17-run plan for a new column.
#
# Source: MoSeS scouting data packaged with measure (CC BY 4.0, Zenodo 22109729).
suppressMessages({
  library(measure)
  library(dplyr)
})
args <- commandArgs(trailingOnly = TRUE)
folder <- args[[1]]
short <- identical(args[-1], "short")
read_source <- function(name) {
  read.csv(
    system.file("extdata", "lc-scouting", name, package = "measure"),
    na.strings = ""
  )
}
dir.create(folder, recursive = TRUE, showWarnings = FALSE)

methods <- read_source("methods.csv") |>
  filter(split == "train")
start <- methods |>
  summarise(start = B[1], .by = run_id) |>
  arrange(as.integer(sub("Experiment_", "", run_id)))
if (short) {
  start <- start |>
    mutate(low = start < 0.236) |>
    filter(low | row_number() %% 3 == 1, .by = low)
}
methods <- methods |>
  semi_join(start, by = "run_id") |>
  select(run_id, split, time, B, flow_rate)

named <- read_source("peaks.csv") |>
  left_join(
    read_source("widths.csv") |> select(run_id, analyte_id, fwhm_min),
    by = c("run_id", "analyte_id")
  ) |>
  semi_join(methods, by = "run_id") |>
  select(run_id, analyte_id, status, location, feature_id, fwhm_min)
early <- read_source("features.csv") |>
  inner_join(start, by = "run_id") |>
  filter(is.na(annotation), between(uv_apex_min, 0.85, 0.98), start < 0.236) |>
  transmute(
    run_id,
    analyte_id = "unnamed early peak",
    status = "observed",
    location = uv_apex_min,
    feature_id,
    fwhm_min = uv_fwhm_min
  )
stopifnot(!anyDuplicated(early$run_id))

write.csv(methods, file.path(folder, "methods.csv"), row.names = FALSE)
write.csv(
  bind_rows(named, early),
  file.path(folder, "peaks.csv"),
  row.names = FALSE,
  na = ""
)
