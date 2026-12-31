# A constrained R worker for the separations MCP prototype. JSON is exchanged
# over stdin/stdout; R expressions never come from the caller. File paths come only
# from the service, which has already confined them to operator-approved folders.
suppressPackageStartupMessages(library(jsonlite))

# Load the backends before waiting for a request, so that a process started ahead
# of time answers at once. Packages may print; only JSON belongs on stdout.
sink(stderr())
for (name in c("Matrix", "recipes", "measure", "measure.sec")) {
  requireNamespace(name, quietly = TRUE)
}
sink()

# Size and time of the installed code of every loaded package, and where a new
# R session would find that package now.
loaded_code_state <- function(packages) {
  files <- file.path(
    vapply(packages, getNamespaceInfo, character(1), which = "path"),
    "Meta",
    "package.rds"
  )
  list(
    code = file.info(files, extra_cols = FALSE)[c("size", "mtime")],
    found = vapply(
      packages,
      function(name) system.file(package = name, lib.loc = .libPaths()),
      character(1)
    )
  )
}
preloaded <- setdiff(loadedNamespaces(), "base")
preloaded_state <- loaded_code_state(preloaded)

request <- readLines(file("stdin"), warn = FALSE)
if (length(request) == 0L) {
  # The service stopped without sending a request.
  quit(save = "no", status = 0L)
}
if (!identical(loaded_code_state(preloaded), preloaded_state)) {
  # Results would come from code that is no longer the installed code.
  quit(save = "no", status = 75L)
}
input <- fromJSON(paste(request, collapse = "\n"), simplifyVector = FALSE)
warning_state <- new.env(parent = emptyenv())
warning_state$seen <- character()

package_versions <- function() {
  names <- c("measure", "measure.sec", "recipes", "Matrix")
  stats::setNames(
    lapply(names, function(name) {
      if (requireNamespace(name, quietly = TRUE)) {
        as.character(utils::packageVersion(name))
      } else {
        NULL
      }
    }),
    names
  )
}

# A package version alone does not distinguish an unreleased development
# checkout from another build with the same DESCRIPTION version.
package_code_fingerprints <- function() {
  names <- c("measure", "measure.sec")
  stats::setNames(
    lapply(names, function(name) {
      if (!requireNamespace(name, quietly = TRUE)) {
        return(NULL)
      }
      code_file <- file.path(
        system.file(package = name),
        "R",
        paste0(name, ".rdb")
      )
      if (!file.exists(code_file)) {
        return(NULL)
      }
      compiled <- sort(list.files(
        system.file("libs", package = name),
        full.names = TRUE,
        recursive = TRUE
      ))
      digests <- unname(as.character(tools::md5sum(c(code_file, compiled))))
      if (length(digests) == 1L) {
        return(digests)
      }
      # A package with compiled code gets one digest over all of its parts.
      combined <- tempfile("measure-code-")
      on.exit(unlink(combined))
      writeLines(digests, combined, sep = "\n")
      unname(as.character(tools::md5sum(combined)))
    }),
    names
  )
}

sec_window_supported <- function() {
  requireNamespace("measure.sec", quietly = TRUE) &&
    "scope" %in% names(formals(measure.sec::step_sec_integration_window))
}

as_num <- function(x) as.numeric(unlist(x, use.names = FALSE))

# Native acquisition inputs are passed as exact UTF-8 members rather than
# paths. The R package reader remains the authority for the bundle format;
# this adapter only bounds the transport and writes the already-validated
# member bytes to a private temporary directory.
native_bundle_files <- list(
  csv = c(
    "manifest.dcf",
    "samples.csv",
    "injections.csv",
    "channels.csv",
    "sources.csv",
    "curves.csv",
    "points.csv",
    "streams.csv",
    "scans.csv",
    "scan_points.csv",
    "arrays.csv",
    "array_axes.csv",
    "array_points.csv"
  ),
  tsv = c(
    "manifest.dcf",
    "samples.tsv",
    "injections.tsv",
    "channels.tsv",
    "sources.tsv",
    "curves.tsv",
    "points.tsv",
    "streams.tsv",
    "scans.tsv",
    "scan_points.tsv",
    "arrays.tsv",
    "array_axes.tsv",
    "array_points.tsv"
  )
)
native_bundle_files$csv_parser <- c(
  native_bundle_files$csv,
  "parser-manifest.dcf",
  "parser.csv"
)
native_bundle_files$tsv_parser <- c(
  native_bundle_files$tsv,
  "parser-manifest.dcf",
  "parser.tsv"
)
native_bundle_max_bytes <- 4000000L
native_bundle_max_file_bytes <- native_bundle_max_bytes
native_trace_max_rows <- 50000L
native_trace_max_points <- 100000L
native_dad_max_points <- 4096L
native_array_identity_max_items <- 128L
native_array_identity_max_bytes <- 48L * 1024L

as_native_text <- function(x, field, max_bytes = NULL) {
  if (
    !is.character(x) ||
      length(x) != 1L ||
      is.na(x) ||
      Encoding(x) == "bytes" ||
      !validUTF8(x)
  ) {
    stop(field, " must be one nonmissing UTF-8 string.")
  }
  bytes <- charToRaw(x)
  if (any(as.integer(bytes) == 0L)) {
    stop(field, " must not contain NUL bytes.")
  }
  if (!is.null(max_bytes) && length(bytes) > max_bytes) {
    stop(field, " exceeds the per-file byte limit.")
  }
  x
}

native_bundle_input <- function(input) {
  files <- input$files
  if (
    !is.list(files) ||
      is.data.frame(files) ||
      is.null(names(files)) ||
      anyNA(names(files)) ||
      anyDuplicated(names(files))
  ) {
    stop("files must be a named object of bundle members.")
  }
  matching <- Filter(
    function(nameset) setequal(names(files), nameset),
    native_bundle_files
  )
  if (length(matching) != 1L) {
    stop(
      "files must contain exactly the fixed CSV or TSV bundle members."
    )
  }
  ordered_names <- matching[[1L]]
  sizes <- vapply(
    ordered_names,
    function(name) {
      value <- as_native_text(files[[name]], paste0("files.", name))
      length(charToRaw(value))
    },
    integer(1)
  )
  if (any(sizes > native_bundle_max_file_bytes)) {
    stop("A native acquisition bundle member exceeds the per-file byte limit.")
  }
  total <- sum(sizes)
  if (!is.finite(total) || total > native_bundle_max_bytes) {
    stop("The native acquisition bundle exceeds the cumulative byte limit.")
  }
  list(
    files = files,
    names = ordered_names,
    bytes = sizes,
    total_bytes = total
  )
}

with_native_acquisition <- function(input, callback) {
  bundle <- native_bundle_input(input)
  directory <- tempfile("measure-native-acquisition-")
  dir.create(directory, mode = "0700")
  on.exit(unlink(directory, recursive = TRUE, force = TRUE), add = TRUE)
  for (name in bundle$names) {
    connection <- file(file.path(directory, name), open = "wb")
    writeBin(charToRaw(bundle$files[[name]]), connection)
    close(connection)
  }
  acquisition <- measure::read_measure_acquisition(
    directory,
    max_bytes = native_bundle_max_bytes
  )
  bundle$parser <- native_parser_declaration(
    acquisition,
    has_sidecar = "parser-manifest.dcf" %in% bundle$names
  )
  callback(acquisition, bundle)
}

native_nullable <- function(x) {
  if (length(x) == 0L || is.na(x[[1L]])) {
    NULL
  } else {
    unname(x[[1L]])
  }
}

native_parser_scalar <- function(x, field, nullable = TRUE) {
  if (
    is.null(x) ||
      length(x) == 0L ||
      (length(x) == 1L && is.na(x[[1L]]))
  ) {
    if (nullable) {
      return(NULL)
    }
    stop(field, " is missing from the parser declaration.")
  }
  if (!is.character(x) || length(x) != 1L || !validUTF8(x[[1L]])) {
    stop(field, " must be one UTF-8 string in the parser declaration.")
  }
  unname(x[[1L]])
}

native_parser_declaration <- function(acquisition, has_sidecar) {
  if (!isTRUE(has_sidecar)) {
    return(NULL)
  }
  required <- c("measure_parser", "validate_measure_parser_declaration")
  if (
    !requireNamespace("measure", quietly = TRUE) ||
      !all(required %in% getNamespaceExports("measure"))
  ) {
    stop(
      "The installed measure backend cannot validate parser declaration sidecars."
    )
  }
  declaration <- measure::measure_parser(acquisition)
  if (is.null(declaration)) {
    stop(
      "The installed measure backend dropped the parser declaration sidecar."
    )
  }
  measure::validate_measure_parser_declaration(
    declaration,
    target = acquisition
  )
  source_digests <- declaration$source_digests
  digest_rows <- if (nrow(source_digests) == 0L) {
    list()
  } else {
    lapply(seq_len(nrow(source_digests)), function(i) {
      list(
        source_id = native_parser_scalar(
          source_digests$source_id[[i]],
          "source_digest.source_id",
          FALSE
        ),
        source_sha256 = native_parser_scalar(
          source_digests$source_sha256[[i]],
          "source_digest.source_sha256",
          FALSE
        )
      )
    })
  }
  list(
    parser_name = native_parser_scalar(
      declaration$parser_name,
      "parser_name",
      FALSE
    ),
    parser_version = native_parser_scalar(
      declaration$parser_version,
      "parser_version",
      FALSE
    ),
    source_format = native_parser_scalar(
      declaration$source_format,
      "source_format",
      FALSE
    ),
    profile = native_parser_scalar(declaration$profile, "profile", FALSE),
    profile_version = native_parser_scalar(
      declaration$profile_version,
      "profile_version",
      FALSE
    ),
    source_digests = digest_rows,
    omitted_fields = as.list(unname(declaration$omitted_fields)),
    assumptions = as.list(unname(declaration$assumptions))
  )
}

native_context_rows <- function(acquisition) {
  record <- acquisition$record
  list(
    samples = lapply(record$samples$sample_id, identity),
    injections = lapply(seq_len(nrow(record$injections)), function(i) {
      list(
        injection_id = record$injections$injection_id[[i]],
        sample_id = record$injections$sample_id[[i]]
      )
    }),
    channels = lapply(seq_len(nrow(record$channels)), function(i) {
      list(
        channel_id = record$channels$channel_id[[i]],
        channel_name = native_nullable(record$channels$channel_name[i])
      )
    }),
    sources = lapply(seq_len(nrow(record$sources)), function(i) {
      list(
        source_id = record$sources$source_id[[i]],
        source_name = native_nullable(record$sources$source_name[i]),
        source_sha256 = native_nullable(record$sources$source_sha256[i])
      )
    })
  )
}

native_stream_rows <- function(acquisition) {
  streams <- acquisition$streams
  lapply(seq_len(nrow(streams)), function(i) {
    list(
      stream_id = streams$stream_id[[i]],
      injection_id = streams$injection_id[[i]],
      channel_id = streams$channel_id[[i]],
      kind = streams$kind[[i]],
      source_id = native_nullable(streams$source_id[i]),
      time_unit = native_nullable(streams$time_unit[i]),
      mz_unit = native_nullable(streams$mz_unit[i]),
      value_name = native_nullable(streams$value_name[i]),
      value_unit = native_nullable(streams$value_unit[i])
    )
  })
}

native_array_identity_rows <- function(acquisition) {
  arrays <- acquisition$arrays
  count <- nrow(arrays)
  if (count == 0L) {
    return(list())
  }
  limit <- min(count, native_array_identity_max_items)
  rows <- list()
  for (i in seq_len(limit)) {
    candidate <- list(
      array_id = arrays$array_id[[i]],
      stream_id = arrays$stream_id[[i]],
      point_count = as.integer(nrow(arrays$.measures[[i]]))
    )
    trial <- c(rows, list(candidate))
    serialized <- jsonlite::toJSON(trial, auto_unbox = TRUE, null = "null")
    if (length(charToRaw(serialized)) > native_array_identity_max_bytes) {
      break
    }
    rows <- trial
  }
  rows
}

native_status_counts <- function(values) {
  counts <- table(values, useNA = "no")
  as.list(stats::setNames(as.integer(counts), names(counts)))
}

native_inspection <- function(acquisition, bundle) {
  scan_points <- sum(vapply(acquisition$scans$.measures, nrow, integer(1)))
  array_points <- sum(vapply(acquisition$arrays$.measures, nrow, integer(1)))
  record_counts <- summary(acquisition)$counts
  context <- native_context_rows(acquisition)
  counts <- c(
    as.list(record_counts),
    list(
      scan_points = scan_points,
      array_points = array_points
    )
  )
  inspection_summary <- list(
    counts = counts,
    scan_status_counts = native_status_counts(acquisition$scans$scan_status),
    streams = native_stream_rows(acquisition),
    samples = context$samples,
    injections = context$injections,
    channels = context$channels,
    sources = context$sources
  )
  if (nrow(acquisition$arrays) > 0L) {
    inspection_summary$arrays <- native_array_identity_rows(acquisition)
  }
  if (!is.null(bundle$parser)) {
    inspection_summary$parser <- bundle$parser
  }
  list(
    profile = "measure-acquisition-inspection/1",
    summary = inspection_summary,
    provenance = list(
      operation = "inspect_acquisition",
      backend = "measure",
      package = as.character(utils::packageVersion("measure")),
      bundle_bytes = bundle$total_bytes,
      source_ids = acquisition$record$sources$source_id,
      source_sha256 = acquisition$record$sources$source_sha256,
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      r_version = as.character(getRversion())
    )
  )
}

native_dad_selection <- function(input) {
  array_id <- as_native_text(input$array_id, "array_id")
  time_axis <- input$time_axis
  if (
    is.logical(time_axis) ||
      !is.numeric(time_axis) ||
      length(time_axis) != 1L ||
      !is.finite(time_axis) ||
      time_axis != floor(time_axis) ||
      !time_axis %in% c(1, 2)
  ) {
    stop("time_axis must be exactly 1 or 2.")
  }
  native_dad_range <- function(value, field, positive = FALSE) {
    if (is.null(value)) {
      return(NULL)
    }
    values <- if (
      is.list(value) &&
        is.null(names(value)) &&
        length(value) == 2L &&
        all(
          vapply(
            value,
            function(item) {
              is.numeric(item) &&
                !is.logical(item) &&
                length(item) == 1L
            },
            logical(1)
          )
        )
    ) {
      vapply(value, as.numeric, numeric(1))
    } else {
      NULL
    }
    if (
      is.null(values) ||
        is.logical(values) ||
        !is.numeric(values) ||
        length(values) != 2L ||
        !all(is.finite(values)) ||
        values[[1L]] > values[[2L]] ||
        (positive && any(values <= 0))
    ) {
      stop(
        field,
        " must be two finite, ordered numbers",
        if (positive) " with positive endpoints" else "",
        "."
      )
    }
    as.numeric(values)
  }
  time_range <- native_dad_range(input$time_range, "time_range")
  wavelength_range <- native_dad_range(
    input$wavelength_range,
    "wavelength_range",
    positive = TRUE
  )
  list(
    array_id = array_id,
    time_axis = as.integer(time_axis),
    time_range = time_range,
    wavelength_range = wavelength_range,
    has_window = !is.null(time_range) || !is.null(wavelength_range)
  )
}

native_dad_unit <- function(units, index, field) {
  if (
    is.null(units) ||
      length(units) != 2L ||
      is.na(units[[index]]) ||
      !nzchar(trimws(units[[index]], whitespace = "[\\h\\v]"))
  ) {
    stop(field, " must be a known nonblank unit for both array axes.")
  }
  unname(units[[index]])
}

# A deconvolution does not need units, so an undeclared one stays missing.
native_dad_labels <- function(acquisition, selection) {
  arrays <- acquisition$arrays
  position <- match(selection$array_id, arrays$array_id)
  units <- attr(arrays$.measures[[position]], "dim_units", exact = TRUE)
  stream <- match(arrays$stream_id[[position]], acquisition$streams$stream_id)
  list(
    injection_id = native_nullable(acquisition$streams$injection_id[stream]),
    time_unit = native_nullable(units[selection$time_axis]),
    wavelength_unit = native_nullable(units[3L - selection$time_axis]),
    value_unit = native_nullable(acquisition$streams$value_unit[stream])
  )
}

# Compare the fit with the data at the wavelength where each component is
# strongest, and at the one with the largest residuals. The data here already
# have any requested baseline removed.
native_dad_fits <- function(result) {
  strongest <- match(result$components$max_wavelength, result$wavelengths)
  worst <- which.max(colSums(result$residuals^2))
  shown <- sort(unique(c(strongest, worst)))
  lapply(shown, function(j) {
    fitted <- unname(result$reconstruction[, j])
    residual <- unname(result$residuals[, j])
    list(
      wavelength = result$wavelengths[[j]],
      observed = I(fitted + residual),
      fitted = I(fitted),
      residual = I(residual)
    )
  })
}

native_dad_plane <- function(acquisition, selection) {
  arrays <- acquisition$arrays
  array_position <- match(selection$array_id, arrays$array_id)
  if (is.na(array_position)) {
    stop("The requested array_id was not found in the acquisition.")
  }
  stream_id <- arrays$stream_id[[array_position]]
  stream_position <- match(stream_id, acquisition$streams$stream_id)
  if (is.na(stream_position)) {
    stop("The selected array refers to an unknown stream.")
  }

  measure <- arrays$.measures[[array_position]]
  point_count <- nrow(measure)
  source_rows <- arrays$.source_rows[[array_position]]
  saturated <- arrays$.saturated[[array_position]]
  if (
    length(source_rows) != point_count ||
      length(saturated) != point_count
  ) {
    stop("The selected array lineage and saturation masks do not align.")
  }

  time_axis <- selection$time_axis
  wavelength_axis <- 3L - time_axis
  dim_units <- attr(measure, "dim_units", exact = TRUE)
  time_unit <- native_dad_unit(dim_units, time_axis, "time_unit")
  wavelength_unit <- native_dad_unit(
    dim_units,
    wavelength_axis,
    "wavelength_unit"
  )
  time <- as.numeric(measure[[paste0("location_", time_axis)]])
  wavelength <- as.numeric(
    measure[[paste0("location_", wavelength_axis)]]
  )
  if (!all(is.finite(time)) || !all(is.finite(wavelength))) {
    stop("DAD time and wavelength coordinates must be finite.")
  }
  if (any(wavelength <= 0)) {
    stop("DAD wavelengths must be positive.")
  }
  if (anyDuplicated(data.frame(time = time, wavelength = wavelength))) {
    stop("DAD time and wavelength coordinate pairs must be unique.")
  }

  value <- as.numeric(measure$value)
  if (any(is.nan(value)) || any(!is.na(value) & !is.finite(value))) {
    stop("DAD values must be finite or NA.")
  }
  selected <- rep(TRUE, point_count)
  if (!is.null(selection$time_range)) {
    selected <- selected &
      time >= selection$time_range[[1L]] &
      time <= selection$time_range[[2L]]
  }
  if (!is.null(selection$wavelength_range)) {
    selected <- selected &
      wavelength >= selection$wavelength_range[[1L]] &
      wavelength <= selection$wavelength_range[[2L]]
  }
  selected_indices <- which(selected)
  selected_count <- length(selected_indices)
  if (selected_count > native_dad_max_points) {
    if (selection$has_window) {
      stop("The selected DAD window exceeds the 4096 observed-point limit.")
    }
    stop("The selected DAD array exceeds the 4096 observed-point limit.")
  }
  points <- lapply(selected_indices, function(i) {
    list(
      point_index = as.integer(i),
      time = time[[i]],
      wavelength = wavelength[[i]],
      value = native_nullable(value[i]),
      source_row = native_nullable(source_rows[i]),
      saturated = native_nullable(saturated[i])
    )
  })

  stream <- acquisition$streams[stream_position, , drop = FALSE]
  result <- list(
    array_id = selection$array_id,
    stream_id = stream$stream_id[[1L]],
    injection_id = stream$injection_id[[1L]],
    channel_id = stream$channel_id[[1L]],
    source_id = native_nullable(stream$source_id[1L]),
    time_unit = time_unit,
    wavelength_unit = wavelength_unit,
    value_unit = native_nullable(stream$value_unit[1L]),
    points = points,
    packages = package_versions(),
    installed_r_code_md5 = package_code_fingerprints(),
    r_version = as.character(getRversion())
  )
  if (selection$has_window) {
    result$native_point_count <- as.integer(point_count)
  }
  result
}

native_trace_scalar <- function(x, field, minimum = -Inf) {
  values <- suppressWarnings(as_num(x))
  if (
    length(values) != 1L ||
      !is.finite(values[[1L]]) ||
      values[[1L]] < minimum ||
      values[[1L]] != floor(values[[1L]])
  ) {
    stop(field, " must be one finite whole-number scalar.")
  }
  as.integer(values[[1L]])
}

native_trace_selection <- function(input) {
  stream_id <- as_native_text(input$stream_id, "stream_id")
  polarity <- as_native_text(input$polarity, "polarity")
  if (!polarity %in% c("positive", "negative")) {
    stop("polarity must be exactly 'positive' or 'negative'.")
  }
  ms_level <- native_trace_scalar(input$ms_level, "ms_level", minimum = 1)
  mz_min <- input$mz_min
  mz_max <- input$mz_max
  if (is.null(mz_min) && is.null(mz_max)) {
    mz_range <- NULL
  } else {
    if (is.null(mz_min) || is.null(mz_max)) {
      stop("mz_min and mz_max must both be supplied for an XIC.")
    }
    mz_min <- suppressWarnings(as_num(mz_min))
    mz_max <- suppressWarnings(as_num(mz_max))
    if (
      length(mz_min) != 1L ||
        length(mz_max) != 1L ||
        !is.finite(mz_min) ||
        !is.finite(mz_max) ||
        mz_min <= 0 ||
        mz_max <= 0 ||
        mz_min > mz_max
    ) {
      stop(
        "mz_min and mz_max must be finite positive scalars with mz_min <= mz_max."
      )
    }
    mz_range <- c(as.numeric(mz_min), as.numeric(mz_max))
  }
  list(
    stream_id = stream_id,
    polarity = polarity,
    ms_level = ms_level,
    mz_range = mz_range
  )
}

native_trace_rows <- function(acquisition, trace) {
  scans <- acquisition$scans
  points <- vector("list", nrow(trace))
  source_rows <- vector("list", sum(trace$selected_points))
  next_source <- 0L
  scan_positions <- match(trace$scan_id, scans$scan_id)
  for (i in seq_len(nrow(trace))) {
    row <- trace[i, , drop = FALSE]
    scan_id <- row$scan_id[[1L]]
    scan_position <- scan_positions[[i]]
    if (is.na(scan_position)) {
      stop("The trace returned a scan that is absent from the acquisition.")
    }
    measures <- scans$.measures[[scan_position]]
    raw_source_rows <- scans$.source_rows[[scan_position]]
    raw_saturated <- scans$.saturated[[scan_position]]
    point_indices <- row$.point_indices[[1L]]
    if (is.null(point_indices)) {
      point_indices <- integer()
    } else {
      point_indices <- as.integer(point_indices)
    }
    if (length(point_indices) > 0L) {
      for (j in seq_along(point_indices)) {
        point_index <- point_indices[[j]]
        if (
          point_index < 1L ||
            point_index > nrow(measures) ||
            length(raw_source_rows) != nrow(measures) ||
            length(raw_saturated) != nrow(measures)
        ) {
          stop("The trace returned a point index outside its source scan.")
        }
        next_source <- next_source + 1L
        source_rows[[next_source]] <- list(
          scan_id = scan_id,
          point_index = point_index,
          source_row = native_nullable(raw_source_rows[point_index]),
          mz = as.numeric(measures$location[[point_index]]),
          intensity = native_nullable(measures$value[point_index]),
          saturated = native_nullable(raw_saturated[point_index])
        )
      }
    }
    points[[i]] <- list(
      scan_id = scan_id,
      scan_index = as.integer(row$scan_index[[1L]]),
      source_scan_id = native_nullable(row$source_scan_id[1L]),
      retention_time = as.numeric(row$retention_time[[1L]]),
      value = native_nullable(row$value[1L]),
      status = row$status[[1L]],
      selected_points = as.integer(row$selected_points[[1L]]),
      saturation_unknown = as.logical(row$saturation_unknown[[1L]])
    )
  }
  list(points = points, source_rows = source_rows)
}

native_trace_extraction <- function(acquisition, selection, bundle) {
  trace <- measure::measure_ms_trace(
    acquisition,
    stream_id = selection$stream_id,
    polarity = selection$polarity,
    ms_level = selection$ms_level,
    mz_range = selection$mz_range
  )
  if (nrow(trace) > native_trace_max_rows) {
    stop("The extracted trace exceeds the scan-row limit.")
  }
  selected_count <- sum(as_num(trace$selected_points))
  if (!is.finite(selected_count) || selected_count > native_trace_max_points) {
    stop("The extracted trace exceeds the selected-point limit.")
  }
  rows <- native_trace_rows(acquisition, trace)
  if (length(rows$source_rows) > native_trace_max_points) {
    stop("The extracted trace exceeds the source-row limit.")
  }
  processing <- attr(trace, "processing")
  if (!is.list(processing)) {
    stop("The measure backend returned no processing metadata.")
  }
  result <- list(
    points = rows$points,
    source_rows = rows$source_rows,
    processing = processing,
    packages = package_versions(),
    installed_r_code_md5 = package_code_fingerprints(),
    r_version = as.character(getRversion())
  )
  if (!is.null(bundle$parser)) {
    result$parser <- bundle$parser
  }
  result
}

project_peak_rows <- function(value) {
  required <- c(
    "peak_id",
    "location",
    "height",
    "left_base",
    "right_base",
    "area"
  )
  optional <- c(
    "area_basis",
    "prominence",
    "fwhm",
    "width_05",
    "width_10",
    "width_base",
    "tailing_factor",
    "asymmetry",
    "plates",
    "plates_tangent",
    "plates_foley_dorsey",
    "resolution",
    "peak_valley_ratio",
    "retention_factor",
    "selectivity",
    "snr",
    "snr_mad",
    "saturated",
    "cluster_id",
    "fit_model_name",
    "fit_r_squared"
  )
  peaks <- as.data.frame(value)
  if (nrow(peaks) == 0L) {
    return(list())
  }
  missing <- setdiff(required, names(peaks))
  if (length(missing) > 0L) {
    stop("The peak backend returned a malformed nonempty peak table.")
  }
  peaks[, c(required, intersect(optional, names(peaks))), drop = FALSE]
}

peak_ranges_overlap <- function(peaks) {
  if (!is.data.frame(peaks) || nrow(peaks) < 2L) {
    return(FALSE)
  }
  left <- suppressWarnings(as_num(peaks$left_base))
  right <- suppressWarnings(as_num(peaks$right_base))
  finite <- is.finite(left) & is.finite(right) & right > left
  if (sum(finite) < 2L) {
    return(FALSE)
  }
  order_index <- order(left[finite], right[finite])
  left <- left[finite][order_index]
  right <- right[finite][order_index]
  furthest_right <- right[[1]]
  for (index in seq.int(2L, length(left))) {
    if (left[[index]] < furthest_right) {
      return(TRUE)
    }
    furthest_right <- max(furthest_right, right[[index]])
  }
  FALSE
}

# The service checks roles, units and window coverage first. Item numbers stand
# in for sample and injection IDs, which are unique only within a dataset.
batch_quantitation <- function(input) {
  if (!"measure_quantify_batch" %in% getNamespaceExports("measure")) {
    stop("The installed measure does not provide measure_quantify_batch().")
  }
  method <- input$method
  integration <- input$integration
  injections <- method$injections
  number <- function(x) if (is.null(x)) NA_real_ else as.numeric(x)
  ordinal <- vapply(injections, function(x) as.integer(x$ordinal), integer(1))
  item <- paste0("item-", ordinal)

  record <- measure::measure_record(
    samples = tibble::tibble(sample_id = item),
    injections = tibble::tibble(injection_id = item, sample_id = item),
    channels = tibble::tibble(channel_id = "signal", channel_name = "signal"),
    curves = tibble::tibble(
      curve_id = item,
      injection_id = item,
      channel_id = "signal",
      .measures = lapply(input$traces, function(x) {
        measure::new_measure_tbl(as_num(x$axis), as_num(x$signal))
      })
    )
  )
  istd_window <- if (is.null(method$internal_standard_window)) {
    NULL
  } else {
    as_num(method$internal_standard_window)
  }
  istd_conc <- if (is.null(method$internal_standard_conc)) {
    NULL
  } else {
    as.numeric(method$internal_standard_conc)
  }
  istd_name <- if (is.null(istd_window)) {
    NULL
  } else if (is.null(method$internal_standard_name)) {
    "ISTD"
  } else {
    method$internal_standard_name
  }

  batch <- measure::measure_quantify_batch(
    record,
    manifest = tibble::tibble(
      injection_id = item,
      injection_type = vapply(injections, function(x) x$role, character(1)),
      nominal_conc = vapply(
        injections,
        function(x) number(x$nominal_concentration),
        numeric(1)
      ),
      dilution_factor = vapply(
        injections,
        function(x) number(x$dilution_factor),
        numeric(1)
      )
    ),
    window = as_num(method$retention_window),
    analyte = method$analyte,
    conc_unit = method$concentration_unit,
    calibration_revision = method$calibration_revision,
    peak_algorithm = "prominence",
    min_height = integration$min_height,
    min_prominence = integration$min_prominence,
    min_distance = integration$min_distance,
    integration_method = "trapezoid",
    baseline = integration$integration_baseline,
    model = "linear",
    weights = method$weighting,
    lloq = method$lower_limit,
    uloq = method$upper_limit,
    qc_acceptance_pct = method$acceptance_percent,
    blank_max_pct_lloq = method$blank_percent_of_lower_limit,
    istd_window = istd_window,
    istd_name = istd_name,
    istd_conc = istd_conc
  )

  fit <- batch$calibration$model
  coefficients <- stats::coef(fit)
  slope <- unname(coefficients["nominal_conc"])
  if (!is.finite(slope) || slope <= 0) {
    stop("The fitted calibration slope must be positive and finite.")
  }
  if (fit$df.residual <= 0) {
    warning(
      "Calibration has no residual degrees of freedom; too few standards had one usable peak."
    )
  }
  rows <- batch$results
  fitted <- stats::model.frame(fit)$nominal_conc

  # Optional flat-top saturation check per injection when measure_peak_sst exists
  has_sst <- "measure_peak_sst" %in% getNamespaceExports("measure")
  saturated_flags <- rep(NA, nrow(rows))
  if (has_sst) {
    for (idx in seq_len(nrow(rows))) {
      if (is.finite(rows$left_base[idx]) && is.finite(rows$right_base[idx])) {
        tr <- input$traces[[idx]]
        pk_one <- data.frame(
          location = rows$peak_location[idx],
          left_base = rows$left_base[idx],
          right_base = rows$right_base[idx]
        )
        saturated_flags[idx] <- measure::measure_peak_sst(
          as_num(tr$axis),
          as_num(tr$signal),
          pk_one,
          properties = "saturated"
        )$saturated[[1L]]
      }
    }
  }

  # Export fitted calibration covariance so measure_methods computes inverse-regression SE
  sigma_fit <- batch$calibration$diagnostics$sigma
  vc <- tryCatch(stats::vcov(fit), error = function(e) NULL)
  cal_covariance <- if (
    !is.null(vc) &&
      all(c("(Intercept)", "nominal_conc") %in% rownames(vc))
  ) {
    list(
      intercept = unname(vc["(Intercept)", "(Intercept)"]),
      slope = unname(vc["nominal_conc", "nominal_conc"]),
      intercept_slope = unname(vc["(Intercept)", "nominal_conc"])
    )
  } else {
    NULL
  }

  inj_df <- data.frame(
    ordinal = ordinal,
    outcome = rows$outcome,
    acceptance = ifelse(
      rows$qc_status %in% c("pass", "fail"),
      rows$qc_status,
      NA
    ),
    peaks_in_window = rows$peak_count,
    peak_location = rows$peak_location,
    peak_height = rows$peak_height,
    left_base = rows$left_base,
    right_base = rows$right_base,
    peak_area = rows$area,
    injected_concentration = rows$estimated_conc,
    reported_concentration = rows$reported_conc,
    deviation_percent = rows$deviation_pct,
    saturated = saturated_flags
  )
  if (!is.null(istd_window) && "istd_area" %in% names(rows)) {
    inj_df$istd_area <- rows$istd_area
    inj_df$response_ratio <- rows$response
  }

  list(
    kind = "batch_quantitation",
    calibration = list(
      response = if (is.null(istd_window)) "peak_area" else "area_ratio",
      model = "linear",
      weighting = method$weighting,
      internal_standard = if (is.null(istd_window)) NULL else istd_name,
      slope = slope,
      intercept = unname(coefficients["(Intercept)"]),
      r_squared = batch$calibration$diagnostics$r_squared,
      residual_standard_error = sigma_fit,
      residual_degrees_of_freedom = fit$df.residual,
      covariance = cal_covariance,
      standards_fitted = stats::nobs(fit),
      standards_declared = sum(rows$injection_type == "standard"),
      lowest_standard = min(fitted),
      highest_standard = max(fitted),
      lower_limit = batch$method$lloq,
      upper_limit = batch$method$uloq,
      blank_area_limit = batch$method$blank_max_area
    ),
    injections = inj_df,
    notes = c(
      "Peaks are assigned by retention window only. This does not verify compound identity or purity.",
      "The reporting limits come from the standards or the caller. They are not validated quantitation limits.",
      "Flat-top detector clipping is flagged in `saturated` when supported by the installed measure backend.",
      if (is.null(istd_window)) {
        "No internal-standard correction is applied; `concentration_se` reflects calibration inverse-regression uncertainty."
      } else {
        "Internal-standard area-ratio normalization is applied; `concentration_se` reflects calibration inverse-regression uncertainty."
      },
      "The service does not store this result. The batch inputs are frozen, so the same call can be repeated."
    ),
    packages = package_versions(),
    installed_r_code_md5 = package_code_fingerprints(),
    r_version = as.character(getRversion())
  )
}

local_reader_support <- function() {
  requireNamespace("measure", quietly = TRUE) &&
    all(
      c("measure_read_delim", "measure_read_chromatogram") %in%
        getNamespaceExports("measure")
    )
}

# JCAMP-DX text and Agilent OpenLab runs share `.dx`, so measure looks inside.
# An older measure cannot, and there the extension decides.
local_file_format <- function(path) {
  if ("measure_file_format" %in% getNamespaceExports("measure")) {
    return(measure::measure_file_format(path))
  }
  if (tolower(tools::file_ext(path)) %in% c("jdx", "jcamp")) {
    "jcamp"
  } else {
    NA_character_
  }
}

read_local_file <- function(path, layout, wavelengths) {
  if (!is.null(layout)) {
    signals <- layout$signal_columns
    columns <- unlist(lapply(signals, function(x) x$column))
    names(columns) <- vapply(signals, function(x) x$channel, character(1))
    record <- measure::measure_read_delim(
      path,
      location = layout$axis_column,
      value = columns,
      decimal = layout$decimal
    )
    record$curves$value_unit <- vapply(
      signals,
      function(x) if (is.null(x$signal_unit)) NA_character_ else x$signal_unit,
      character(1)
    )
    return(record)
  }
  if (identical(local_file_format(path), "jcamp")) {
    return(measure::measure_read_jcamp(path, "s", "i", "signal", "c", "f"))
  }
  if (tolower(tools::file_ext(path)) %in% c("csv", "tsv", "txt")) {
    stop("A text export needs a column layout in `text`.")
  }
  if (!requireNamespace("chromConverter", quietly = TRUE)) {
    stop("Vendor files need the chromConverter R package.")
  }
  measure::measure_read_chromatogram(path, wavelength = wavelengths)
}

read_local_files <- function(input) {
  if (!local_reader_support()) {
    stop("The installed measure cannot read instrument files; update it.")
  }
  wavelengths <- if (is.null(input$wavelengths_nm)) {
    NULL
  } else {
    as_num(input$wavelengths_nm)
  }
  runs <- lapply(input$files, function(path) {
    record <- tryCatch(
      read_local_file(path, input$layout, wavelengths),
      error = function(e) {
        stop(basename(path), ": ", conditionMessage(e), call. = FALSE)
      }
    )
    curves <- record$curves
    list(
      curves = lapply(seq_len(nrow(curves)), function(i) {
        source <- match(curves$source_id[[i]], record$sources$source_id)
        channel <- match(curves$channel_id[[i]], record$channels$channel_id)
        list(
          channel = curves$channel_id[[i]],
          detector = native_nullable(record$channels$channel_name[channel]),
          axis_unit = native_nullable(curves$axis_unit[i]),
          signal_unit = native_nullable(curves$value_unit[i]),
          source_name = record$sources$source_name[[source]],
          source_sha256 = record$sources$source_sha256[[source]],
          axis = I(curves$.measures[[i]]$location),
          signal = I(curves$.measures[[i]]$value)
        )
      })
    )
  })
  list(
    runs = runs,
    packages = package_versions(),
    installed_r_code_md5 = package_code_fingerprints(),
    chromconverter = if (requireNamespace("chromConverter", quietly = TRUE)) {
      as.character(utils::packageVersion("chromConverter"))
    } else {
      NULL
    }
  )
}

# One recipe step as a call. Operations and settings are validated by the
# service; only the names below can run.
recipe_step_call <- function(step) {
  value <- function(name, default) {
    if (is.null(step[[name]])) default else step[[name]]
  }
  axis_range <- if (!is.null(step$range)) as_num(step$range)
  switch(
    step$kind,
    trim = call("step_measure_trim", range = axis_range),
    resample = as.call(c(
      quote(step_measure_resample),
      list(spacing = step$spacing),
      if (!is.null(axis_range)) list(range = axis_range)
    )),
    despike = call(
      "step_measure_despike",
      window = as.integer(step$window),
      threshold = step$threshold,
      max_width = as.integer(step$max_width)
    ),
    baseline = switch(
      step$method,
      ends = call(
        "step_measure_baseline_gpc",
        left_frac = value("end_fraction", 0.05),
        right_frac = value("end_fraction", 0.05)
      ),
      als = call(
        "step_measure_baseline_als",
        lambda = value("stiffness", 1e6),
        p = value("asymmetry", 0.01)
      ),
      airpls = call(
        "step_measure_baseline_airpls",
        lambda = value("stiffness", 1e5)
      ),
      arpls = call(
        "step_measure_baseline_arpls",
        lambda = value("stiffness", 1e5)
      ),
      iarpls = call(
        "step_measure_baseline_iarpls",
        lambda = value("stiffness", 1e5)
      ),
      aspls = call(
        "step_measure_baseline_aspls",
        lambda = value("stiffness", 1e6),
        alpha = value("alpha", 0.5)
      ),
      fastchrom = call(
        "step_measure_baseline_fastchrom",
        window = as.integer(value("window", 51))
      ),
      snip = call(
        "step_measure_baseline_snip",
        iterations = as.integer(value("iterations", 40))
      ),
      polynomial = call(
        "step_measure_baseline_poly",
        degree = as.integer(value("degree", 2)),
        max_iter = 20L
      )
    ),
    align = switch(
      step$method,
      shift = call(
        "step_measure_align_shift",
        max_shift = as.integer(value("max_shift", 10)),
        reference = value("reference", "median")
      ),
      icoshift = call(
        "step_measure_align_icoshift",
        intervals = as.integer(value("intervals", 10)),
        max_shift = as.integer(value("max_shift", 10)),
        co_shift = isTRUE(value("co_shift", TRUE)),
        reference = value("reference", "median")
      )
    ),
    smooth = switch(
      step$method,
      savitzky_golay = call(
        "step_measure_savitzky_golay",
        window_side = as.integer((step$window - 1) / 2),
        degree = as.integer(step$degree)
      ),
      moving_average = call(
        "step_measure_smooth_ma",
        window = as.integer(step$window)
      ),
      median = call(
        "step_measure_smooth_median",
        window = as.integer(step$window)
      )
    ),
    derivative = call(
      "step_measure_derivative",
      order = as.integer(step$order)
    ),
    normalize = switch(
      step$method,
      area = call("step_measure_normalize_auc"),
      sum = call("step_measure_normalize_sum"),
      max = call("step_measure_normalize_max"),
      vector = call("step_measure_normalize_vector"),
      snv = call("step_measure_snv"),
      msc = call("step_measure_msc")
    )
  )
}

run_recipe <- function(input) {
  data <- tibble::tibble(trace = seq_along(input$traces))
  data$signal <- measure::new_measure_list(lapply(input$traces, function(x) {
    measure::new_measure_tbl(
      location = as_num(x$axis),
      value = as_num(x$signal)
    )
  }))
  rec <- recipes::recipe(~., data = data)
  code <- "recipe(~., data = traces)"
  for (step in input$steps) {
    command <- recipe_step_call(step)
    if (is.null(command)) {
      stop("Unsupported recipe step.")
    }
    code <- c(code, paste(deparse(command, width.cutoff = 500L), collapse = ""))
    operation <- getExportedValue("measure", as.character(command[[1L]]))
    rec <- do.call(
      operation,
      c(list(rec), as.list(command)[-1L], list(measures = "signal"))
    )
  }
  out <- recipes::bake(recipes::prep(rec), new_data = NULL)
  list(
    traces = lapply(out$signal, function(x) {
      list(axis = I(x$location), signal = I(x$value))
    }),
    r_code = paste(code, collapse = " |>\n  "),
    packages = package_versions(),
    installed_r_code_md5 = package_code_fingerprints(),
    r_version = as.character(getRversion())
  )
}

analyze <- function(input) {
  if (identical(input$operation, "capabilities")) {
    return(list(
      r_version = as.character(getRversion()),
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      sec_calibrated_curve_support = requireNamespace(
        "measure.sec",
        quietly = TRUE
      ) &&
        all(
          c("mw_col", "mw_scale") %in%
            names(formals(measure.sec::step_sec_mw_averages))
        ) &&
        all(
          c("mw_col", "mw_scale", "integration_range") %in%
            names(formals(measure.sec::step_sec_mw_distribution))
        ),
      sec_automatic_window = sec_window_supported(),
      savitzky_golay_support = requireNamespace("prospectr", quietly = TRUE),
      native_acquisition_support = requireNamespace(
        "measure",
        quietly = TRUE
      ) &&
        all(
          c("read_measure_acquisition", "measure_acquisition") %in%
            getNamespaceExports("measure")
        ),
      parser_declaration_support = requireNamespace(
        "measure",
        quietly = TRUE
      ) &&
        all(
          c("measure_parser", "validate_measure_parser_declaration") %in%
            getNamespaceExports("measure")
        ),
      local_file_support = local_reader_support(),
      vendor_file_support = local_reader_support() &&
        requireNamespace("chromConverter", quietly = TRUE),
      centroid_xic_support = requireNamespace("measure", quietly = TRUE) &&
        "measure_ms_trace" %in% getNamespaceExports("measure"),
      vocabulary_annotations_support = requireNamespace(
        "measure",
        quietly = TRUE
      ) &&
        all(
          c("measure_vocabularies", "measure_annotate") %in%
            getNamespaceExports("measure")
        ),
      step_applicability_support = requireNamespace(
        "measure",
        quietly = TRUE
      ) &&
        all(
          c("measure_step_applicability", "measure_applicable_steps") %in%
            getNamespaceExports("measure")
        )
    ))
  }
  if (
    !requireNamespace("measure", quietly = TRUE) ||
      !requireNamespace("recipes", quietly = TRUE)
  ) {
    stop("The measure and recipes R packages are required.")
  }

  if (identical(input$operation, "read_local_files")) {
    return(read_local_files(input))
  }

  if (identical(input$operation, "recipe")) {
    return(run_recipe(input))
  }

  if (identical(input$operation, "inspect_acquisition")) {
    return(with_native_acquisition(input, native_inspection))
  }

  if (identical(input$operation, "extract_ms_trace")) {
    selection <- native_trace_selection(input)
    return(
      with_native_acquisition(
        input,
        function(acquisition, bundle) {
          native_trace_extraction(acquisition, selection, bundle)
        }
      )
    )
  }

  if (identical(input$operation, "read_dad_plane")) {
    selection <- native_dad_selection(input)
    return(
      with_native_acquisition(
        input,
        function(acquisition, bundle) {
          result <- native_dad_plane(acquisition, selection)
          if (!is.null(bundle$parser)) {
            result$parser <- bundle$parser
          }
          result
        }
      )
    )
  }

  if (identical(input$operation, "analyze_dad")) {
    if (!"measure_dad_deconvolve" %in% getNamespaceExports("measure")) {
      stop(
        "The installed measure backend does not provide measure_dad_deconvolve()."
      )
    }
    selection <- native_dad_selection(input)
    method <- input$method
    return(
      with_native_acquisition(
        input,
        function(acquisition, bundle) {
          n_comp <- if (identical(method$n_components, "auto")) {
            "auto"
          } else {
            as.integer(method$n_components)
          }
          res <- measure::measure_dad_deconvolve(
            data = acquisition,
            array_id = selection$array_id,
            time_axis = selection$time_axis,
            time_range = selection$time_range,
            wavelength_range = selection$wavelength_range,
            baseline = method$baseline,
            n_components = n_comp,
            max_components = as.integer(method$max_components),
            method = method$method,
            shape = method$shape,
            unimodality = isTRUE(method$unimodality),
            max_spectral_cosine = as.numeric(method$max_spectral_cosine)
          )
          comps <- res$components[,
            setdiff(names(res$components), "params"),
            drop = FALSE
          ]
          labels <- native_dad_labels(acquisition, selection)
          out <- list(
            injection_id = labels$injection_id,
            time_unit = labels$time_unit,
            wavelength_unit = labels$wavelength_unit,
            value_unit = labels$value_unit,
            status = res$status,
            n_components = as.integer(res$n_components),
            r_squared = res$r_squared,
            rmse = res$rmse,
            purity = list(
              is_spectrally_homogeneous = isTRUE(
                res$purity$is_spectrally_homogeneous
              ),
              purity_angle = res$purity$purity_angle,
              purity_threshold = res$purity$purity_threshold,
              max_purity_ratio = res$purity$max_purity_ratio,
              estimated_rank = as.integer(res$purity$estimated_rank),
              variance_explained_1 = res$purity$variance_explained_1,
              saturated_scans = as.integer(res$purity$saturated_scans)
            ),
            components = as.data.frame(comps),
            times = I(as.numeric(res$times)),
            wavelengths = I(as.numeric(res$wavelengths)),
            profiles = lapply(seq_len(ncol(res$profiles)), function(j) {
              I(as.numeric(res$profiles[, j]))
            }),
            spectra = lapply(seq_len(nrow(res$spectra)), function(j) {
              I(as.numeric(res$spectra[j, ]))
            }),
            spectral_cosine = lapply(
              seq_len(nrow(res$spectral_cosine)),
              function(i) {
                I(as.numeric(res$spectral_cosine[i, ]))
              }
            ),
            wavelength_fits = native_dad_fits(res),
            residual_rms = list(
              by_time = I(unname(sqrt(rowMeans(res$residuals^2)))),
              by_wavelength = I(unname(sqrt(colMeans(res$residuals^2))))
            ),
            warnings = I(as.character(res$warnings)),
            caveat = res$caveat,
            packages = package_versions(),
            installed_r_code_md5 = package_code_fingerprints(),
            r_version = as.character(getRversion())
          )
          if (length(res$warnings) > 0L) {
            warning_state$seen <- c(
              warning_state$seen,
              as.character(res$warnings)
            )
          }
          if (!is.null(bundle$parser)) {
            out$parser <- bundle$parser
          }
          out
        }
      )
    )
  }

  if (identical(input$operation, "correspondence")) {
    if (!"measure_correspondence" %in% getNamespaceExports("measure")) {
      stop(
        "The installed measure backend does not provide measure_correspondence()."
      )
    }
    spec <- input$spec
    obs_rows <- spec$observations
    num_or_na <- function(x) if (is.null(x)) NA_real_ else as.numeric(x)
    chr_or_na <- function(x) if (is.null(x)) NA_character_ else as.character(x)
    obs_df <- tibble::tibble(
      run_id = vapply(
        obs_rows,
        function(x) as.character(x$run_id),
        character(1)
      ),
      feature_id = vapply(
        obs_rows,
        function(x) as.character(x$feature_id),
        character(1)
      ),
      location = vapply(
        obs_rows,
        function(x) as.numeric(x$location),
        numeric(1)
      ),
      record_level = vapply(
        obs_rows,
        function(x) as.character(x$record_level),
        character(1)
      )
    )
    if (
      any(vapply(
        obs_rows,
        function(x) !is.null(x$predicted_location),
        logical(1)
      ))
    ) {
      obs_df$predicted_location <- vapply(
        obs_rows,
        function(x) num_or_na(x$predicted_location),
        numeric(1)
      )
    }
    if (any(vapply(obs_rows, function(x) !is.null(x$width), logical(1)))) {
      obs_df$width <- vapply(
        obs_rows,
        function(x) num_or_na(x$width),
        numeric(1)
      )
    }
    if (any(vapply(obs_rows, function(x) !is.null(x$area), logical(1)))) {
      obs_df$area <- vapply(obs_rows, function(x) num_or_na(x$area), numeric(1))
    }
    if (any(vapply(obs_rows, function(x) !is.null(x$height), logical(1)))) {
      obs_df$height <- vapply(
        obs_rows,
        function(x) num_or_na(x$height),
        numeric(1)
      )
    }
    if (any(vapply(obs_rows, function(x) !is.null(x$polarity), logical(1)))) {
      obs_df$polarity <- vapply(
        obs_rows,
        function(x) chr_or_na(x$polarity),
        character(1)
      )
    }
    if (any(vapply(obs_rows, function(x) !is.null(x$method_id), logical(1)))) {
      obs_df$method_id <- vapply(
        obs_rows,
        function(x) chr_or_na(x$method_id),
        character(1)
      )
    }
    if (
      any(vapply(obs_rows, function(x) !is.null(x$uv_spectrum), logical(1)))
    ) {
      obs_df$uv_spectrum <- lapply(obs_rows, function(x) {
        if (is.null(x$uv_spectrum)) NULL else as_num(x$uv_spectrum)
      })
    }

    ref_df <- NULL
    if (
      !is.null(spec$reference_standards) &&
        length(spec$reference_standards) > 0L
    ) {
      refs <- spec$reference_standards
      ref_df <- tibble::tibble(
        analyte_id = vapply(
          refs,
          function(x) as.character(x$analyte_id),
          character(1)
        ),
        location = vapply(refs, function(x) as.numeric(x$location), numeric(1))
      )
      if (any(vapply(refs, function(x) !is.null(x$analyte_name), logical(1)))) {
        ref_df$analyte_name <- vapply(
          refs,
          function(x) chr_or_na(x$analyte_name),
          character(1)
        )
      }
      if (any(vapply(refs, function(x) !is.null(x$uv_spectrum), logical(1)))) {
        ref_df$uv_spectrum <- lapply(refs, function(x) {
          if (is.null(x$uv_spectrum)) NULL else as_num(x$uv_spectrum)
        })
      }
      if (any(vapply(refs, function(x) !is.null(x$polarity), logical(1)))) {
        ref_df$polarity <- vapply(
          refs,
          function(x) chr_or_na(x$polarity),
          character(1)
        )
      }
      if (any(vapply(refs, function(x) !is.null(x$method_id), logical(1)))) {
        ref_df$method_id <- vapply(
          refs,
          function(x) chr_or_na(x$method_id),
          character(1)
        )
      }
      if (any(vapply(refs, function(x) !is.null(x$rt_tolerance), logical(1)))) {
        ref_df$rt_tolerance <- vapply(
          refs,
          function(x) num_or_na(x$rt_tolerance),
          numeric(1)
        )
      }
    }

    corr <- measure::measure_correspondence(
      observations = obs_df,
      reference_standards = ref_df,
      rt_sigma = as.numeric(spec$rt_sigma),
      rt_max_diff = if (is.null(spec$rt_max_diff)) {
        Inf
      } else {
        as.numeric(spec$rt_max_diff)
      },
      rt_weight = as.numeric(spec$rt_weight),
      width_weight = as.numeric(spec$width_weight),
      uv_weight = if (is.null(spec$uv_weight)) {
        NULL
      } else {
        as.numeric(spec$uv_weight)
      },
      min_uv_cosine = if (is.null(spec$min_uv_cosine)) {
        NULL
      } else {
        as.numeric(spec$min_uv_cosine)
      },
      min_similarity = as.numeric(spec$min_similarity),
      ambiguity_margin = as.numeric(spec$ambiguity_margin),
      cross_method_policy = spec$cross_method_policy,
      assignment_revision = spec$assignment_revision
    )

    return(list(
      tracks = as.data.frame(corr$tracks),
      assignments = as.data.frame(corr$assignments),
      edges = as.data.frame(corr$edges),
      matrix = as.data.frame(corr$matrix),
      reference_matches = as.data.frame(corr$reference_matches),
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      r_version = as.character(getRversion())
    ))
  }

  if (identical(input$operation, "sec_mals")) {
    if (!requireNamespace("measure.sec", quietly = TRUE)) {
      stop("The measure.sec R package is required for SEC-MALS analysis.")
    }
    mals_formals <- names(formals(measure.sec::step_sec_mals))
    if (!all(c("formalism", "fit_order", "output_rg") %in% mals_formals)) {
      stop(
        "The installed measure.sec lacks multi-angle MALS support; install the updated measure.sec package."
      )
    }
    method <- input$method
    conc_trace <- input$concentration_trace
    ls_traces <- input$scattering_traces
    angles <- as_num(method$angles)
    n_ang <- length(angles)
    x <- as_num(conc_trace$axis)
    conc_y <- as_num(conc_trace$signal)

    df <- tibble::tibble(sample_id = as.character(conc_trace$sample_id))
    df$conc <- measure::set_measure_value_metadata(
      measure::new_measure_list(list(measure::new_measure_tbl(x, conc_y))),
      quantity = "mass_concentration",
      unit = conc_trace$signal_unit
    )
    mals_cols <- paste0("ls_", seq_len(n_ang))
    for (j in seq_len(n_ang)) {
      df[[mals_cols[[j]]]] <- measure::new_measure_list(list(
        measure::new_measure_tbl(x, as_num(ls_traces[[j]]$signal))
      ))
    }

    limits <- if (is.null(method$integration_range)) {
      NULL
    } else {
      as_num(method$integration_range)
    }
    cal_const <- if (is.null(method$calibration_constants)) {
      NULL
    } else {
      as_num(method$calibration_constants)
    }
    norm_fac <- if (is.null(method$normalization_factors)) {
      NULL
    } else {
      as_num(method$normalization_factors)
    }

    rec_base <- recipes::recipe(~., data = df)
    if (!is.null(limits)) {
      rec_base <- measure.sec::step_sec_integration_window(
        rec_base,
        measures = "conc",
        start = limits[1L],
        end = limits[2L]
      )
    }

    mals_args <- list(
      rec_base,
      mals_col = mals_cols,
      concentration_col = "conc",
      concentration_unit = method$concentration_unit,
      dn_dc = as.numeric(method$dn_dc),
      wavelength = as.numeric(method$wavelength_nm),
      solvent_ri = as.numeric(method$solvent_ri),
      angles = angles,
      formalism = method$formalism,
      fit_order = as.integer(method$fit_order),
      second_virial = as.numeric(method$second_virial),
      calibration_constant = cal_const,
      normalization_factors = norm_fac,
      output_mw = "mw_mals",
      output_rg = if (n_ang >= 2L) "rg_mals" else NULL,
      output_summary = if (n_ang >= 2L) ".mals_summary" else NULL,
      min_signal = as.numeric(method$min_signal),
      reject_outliers = isTRUE(method$reject_outliers)
    )
    if ("dn_dc_rel_error" %in% mals_formals) {
      mals_args$dn_dc_rel_error <- as.numeric(method$dn_dc_rel_error)
      mals_args$calibration_constant_rel_error <- as.numeric(
        method$calibration_constant_rel_error
      )
      mals_args$injection_mass_rel_error <- as.numeric(
        method$injection_mass_rel_error
      )
      mals_args$dn_dc_in_concentration <- isTRUE(method$dn_dc_in_concentration)
    }
    rec <- do.call(measure.sec::step_sec_mals, mals_args)
    averages <- list(
      recipe = rec,
      measures = "conc",
      mw_col = "mw_mals",
      integration_range = limits,
      include_uncertainty = TRUE
    )
    if (
      "include_budget" %in% names(formals(measure.sec::step_sec_mw_averages))
    ) {
      averages$include_budget <- TRUE
    }
    rec <- do.call(measure.sec::step_sec_mw_averages, averages)
    trained <- recipes::prep(rec)
    out <- recipes::bake(trained, new_data = NULL)

    mals_diag <- if (n_ang >= 2L && ".mals_summary" %in% names(out)) {
      out$.mals_summary[[1L]]
    } else {
      list()
    }
    summary_list <- list(
      mn_g_mol = out$mw_mn[[1L]],
      mw_g_mol = out$mw_mw[[1L]],
      mz_g_mol = out$mw_mz[[1L]],
      mp_g_mol = out$mw_mp[[1L]],
      dispersity = out$mw_dispersity[[1L]]
    )
    if (n_ang >= 2L && length(mals_diag) > 0L) {
      summary_list$rg_z_nm <- mals_diag$rg_z_nm
      summary_list$rg_w_nm <- mals_diag$rg_w_nm
    }

    uncertainty <- list(
      kind = "standard",
      mn_g_mol = if ("mw_mn_uncertainty" %in% names(out)) {
        out$mw_mn_uncertainty[[1L]]
      } else {
        NA_real_
      },
      mw_g_mol = if ("mw_mw_uncertainty" %in% names(out)) {
        out$mw_mw_uncertainty[[1L]]
      } else {
        NA_real_
      },
      mz_g_mol = if ("mw_mz_uncertainty" %in% names(out)) {
        out$mw_mz_uncertainty[[1L]]
      } else {
        NA_real_
      },
      dispersity = if ("mw_dispersity_uncertainty" %in% names(out)) {
        out$mw_dispersity_uncertainty[[1L]]
      } else {
        NA_real_
      }
    )

    budget_df <- if ("mw_uncertainty_budget" %in% names(out)) {
      out$mw_uncertainty_budget[[1L]]
    }

    conformation <- NULL
    if (
      n_ang >= 2L &&
        "rg_mals" %in% names(out) &&
        "measure_sec_conformation" %in% getNamespaceExports("measure.sec")
    ) {
      out_conf <- out
      if (!is.null(limits)) {
        conc_tbl <- out_conf$conc[[1L]]
        outside <- conc_tbl$location < limits[1L] |
          conc_tbl$location > limits[2L]
        conc_tbl$value[outside] <- 0
        out_conf$conc[[1L]] <- conc_tbl
      }
      conf_tbl <- measure.sec::measure_sec_conformation(
        out_conf,
        mw_col = "mw_mals",
        rg_col = "rg_mals",
        concentration_col = "conc"
      )
      conformation <- list(
        slope = conf_tbl$slope[[1L]],
        slope_se = conf_tbl$slope_se[[1L]],
        ci_low = conf_tbl$ci_low[[1L]],
        ci_high = conf_tbl$ci_high[[1L]],
        intercept = conf_tbl$intercept[[1L]],
        r_squared = conf_tbl$r_squared[[1L]],
        n_slices = as.integer(conf_tbl$n_slices[[1L]]),
        regime = conf_tbl$regime[[1L]]
      )
    }

    diagnostics <- list(
      formalism = method$formalism,
      fit_order = as.integer(method$fit_order),
      n_angles = n_ang,
      angles = I(angles),
      calibrated = !is.null(cal_const),
      integration_range = if (is.null(limits)) I(range(x)) else I(limits),
      angular_r2_median = if (length(mals_diag) > 0L) {
        mals_diag$angular_r2_median
      } else {
        NA_real_
      },
      n_outlier_angles = if (length(mals_diag) > 0L) {
        as.integer(mals_diag$n_outlier_angles)
      } else {
        0L
      },
      isotropic_fraction = if (length(mals_diag) > 0L) {
        mals_diag$isotropic_fraction
      } else {
        NA_real_
      }
    )

    notes <- c(
      "Absolute molar mass from SEC-MALS does not depend on polymer calibration standards, but depends directly on dn/dc, laser wavelength, solvent refractive index, and light-scattering calibration constants.",
      "Supplied concentration and scattering traces are assumed baseline-corrected and inter-detector delay aligned.",
      "Only errors that scale Mn and Mw equally cancel in dispersity. Slice-dependent sensitivities can leave a residual contribution."
    )
    if (is.null(budget_df)) {
      notes <- c(
        notes,
        "The installed measure.sec returned no propagated uncertainty budget."
      )
    }

    return(list(
      kind = "sec_mals",
      summary = summary_list,
      uncertainty = uncertainty,
      uncertainty_budget = budget_df,
      conformation = conformation,
      diagnostics = diagnostics,
      notes = notes,
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      r_version = as.character(getRversion())
    ))
  }

  if (identical(input$operation, "quantitation")) {
    method <- input$method
    standards <- data.frame(
      concentration = vapply(
        method$standards,
        function(s) as.numeric(s$concentration),
        numeric(1)
      ),
      response = vapply(
        method$standards,
        function(s) as.numeric(s$response),
        numeric(1)
      )
    )
    calibration <- measure::measure_calibration_fit(
      standards,
      response ~ concentration,
      model = "linear",
      weights = method$weighting,
      origin = method$force_origin
    )
    coefficients <- stats::coef(calibration$model)
    slope <- unname(coefficients["concentration"])
    if (!is.finite(slope) || slope <= 0) {
      stop("The fitted calibration slope must be positive and finite.")
    }
    predicted <- measure::measure_calibration_predict(
      calibration,
      data.frame(response = as.numeric(input$response))
    )$.pred_conc[[1]]
    if (!is.finite(predicted)) {
      stop("The calibration could not produce a finite concentration.")
    }
    limits <- range(standards$concentration)
    outside <- predicted < limits[1] || predicted > limits[2]
    if (outside) {
      warning(
        "Predicted concentration lies outside the supplied standard concentration range."
      )
    }
    intercept <- if ("(Intercept)" %in% names(coefficients)) {
      unname(coefficients["(Intercept)"])
    } else {
      0
    }
    return(list(
      kind = "peak_quantitation",
      summary = list(
        analyte = method$analyte,
        concentration = predicted,
        concentration_unit = method$concentration_unit,
        response = as.numeric(input$response),
        response_unit = method$response_unit,
        outside_standard_range = outside
      ),
      diagnostics = list(
        slope = slope,
        intercept = intercept,
        r_squared = calibration$diagnostics$r_squared,
        residual_standard_error = calibration$diagnostics$sigma,
        residual_degrees_of_freedom = calibration$model$df.residual,
        standard_range = limits,
        standard_results = data.frame(
          standards,
          fitted_response = as.numeric(stats::fitted(calibration$model))
        )
      ),
      notes = c(
        "The caller assigns the peak identity and declares that the standard and unknown response bases match.",
        "No internal-standard correction, dilution factor, detection limit, or uncertainty interval is applied."
      ),
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      r_version = as.character(getRversion())
    ))
  }

  if (identical(input$operation, "batch_quantitation")) {
    return(batch_quantitation(input))
  }

  x <- as_num(input$trace$axis)
  y <- as_num(input$trace$signal)
  dat <- tibble::tibble(trace = input$trace$trace_id)
  dat$signal <- measure::new_measure_list(list(measure::new_measure_tbl(x, y)))
  rec <- recipes::recipe(dat)

  if (identical(input$operation, "chromatogram")) {
    method <- input$method
    if (
      isTRUE(
        method$min_height == 0 &&
          method$min_prominence == 0 &&
          method$min_distance == 0
      )
    ) {
      warning(
        "Peak detection with all thresholds set to zero can retain noise; inspect the signal range and sampling before choosing thresholds."
      )
    }
    if (identical(method$baseline, "als")) {
      rec <- measure::step_measure_baseline_als(
        rec,
        measures = "signal",
        lambda = method$baseline_lambda,
        p = method$baseline_p
      )
    }
    if (identical(method$smoothing, "gaussian")) {
      rec <- measure::step_measure_smooth_gaussian(
        rec,
        measures = "signal",
        sigma = method$smoothing_sigma
      )
    }
    rec <- measure::step_measure_peaks_detect(
      rec,
      measures = "signal",
      algorithm = "prominence",
      min_height = method$min_height,
      min_prominence = method$min_prominence,
      min_distance = method$min_distance
    )
    # Stored methods from before newer options omit default fields.
    overlap_mode <- if (is.null(method$overlap)) "valley" else method$overlap
    fitted_overlap <- overlap_mode %in%
      c("gaussian", "emg", "bemg", "fraser_suzuki", "bigaussian", "auto")
    if (isTRUE(fitted_overlap)) {
      deconv_args <- list(
        rec,
        model = overlap_mode,
        measures_col = "signal"
      )
      if (isTRUE(method$cluster_deconvolution)) {
        if (
          !"cluster" %in% names(formals(measure::step_measure_peaks_deconvolve))
        ) {
          stop(
            "The installed measure backend does not support cluster_deconvolution (requires step_measure_peaks_deconvolve(cluster = TRUE))."
          )
        }
        deconv_args$cluster <- TRUE
      }
      rec <- do.call(measure::step_measure_peaks_deconvolve, deconv_args)
    }
    int_args <- list(
      rec,
      measures = "signal",
      method = "trapezoid",
      baseline = method$integration_baseline
    )
    skim_mode <- if (is.null(method$skim)) "none" else method$skim
    if (!identical(skim_mode, "none")) {
      if (!"skim" %in% names(formals(measure::step_measure_peaks_integrate))) {
        stop(
          "The installed measure backend does not support rider-peak skimming (requires step_measure_peaks_integrate(skim = ...))."
        )
      }
      int_args$skim <- skim_mode
      int_args$skim_ratio <- if (is.null(method$skim_ratio)) {
        10
      } else {
        as.numeric(method$skim_ratio)
      }
    }
    rec <- do.call(measure::step_measure_peaks_integrate, int_args)
    if (isTRUE(method$include_sst)) {
      if (
        !"dead_time" %in% names(formals(measure::step_measure_peaks_properties))
      ) {
        stop(
          "The installed measure backend does not support USP/EP SST metrics (requires step_measure_peaks_properties(properties = 'sst', dead_time = ...))."
        )
      }
      rec <- measure::step_measure_peaks_properties(
        rec,
        properties = "sst",
        measures = "signal",
        dead_time = if (is.null(method$dead_time)) {
          NULL
        } else {
          as.numeric(method$dead_time)
        }
      )
    }
    # Multistart fits draw random starting points.
    set.seed(1L)
    out <- recipes::bake(recipes::prep(rec), new_data = NULL)
    # measure chooses the basis for each peak, including skipped clusters.
    # Extend only fitted components past their bounds to recover their tails.
    if (fitted_overlap) {
      rows <- out$.peaks[[1]]
      fitted <- which(rows[["area_basis"]] == "fitted_component")
      axis_range <- range(x)
      for (i in fitted) {
        rows$area[i] <- measure::peak_model_area(
          rows$fit_model[[i]],
          rows$fit_params[[i]],
          x_range = axis_range
        )
      }
      out$.peaks <- list(rows)
    }
    peaks <- project_peak_rows(out$.peaks[[1]])
    if (!isTRUE(fitted_overlap) && peak_ranges_overlap(peaks)) {
      warning(
        "Peak integration ranges overlap in their interiors; stored peak areas are unchanged and shared signal may contribute to more than one area."
      )
    }
    result <- list(
      kind = "chromatogram",
      peak_count = if (is.data.frame(peaks)) nrow(peaks) else 0L,
      peaks = peaks,
      processed_trace = list(
        axis = out$signal[[1]]$location,
        signal = out$signal[[1]]$value
      ),
      notes = c(
        "Peak areas use the specified baseline and trapezoidal integration; negative integrand values are clipped to zero.",
        "Peak area is detector response, not concentration or compound identity."
      ),
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      r_version = as.character(getRversion())
    )
    if (isTRUE(fitted_overlap)) {
      # Per-cluster quality travels with the paged peak rows. Only a joint
      # fit has a single R-squared for the trace.
      joint <- !isTRUE(method$cluster_deconvolution) &&
        length(fitted) > 0L &&
        !is.null(peaks$fit_r_squared)
      result$diagnostics <- list(
        overlap_model = method$overlap,
        fitted_peak_count = length(fitted),
        overlap_fit_r_squared = if (joint) {
          peaks$fit_r_squared[[1L]]
        } else {
          NA_real_
        }
      )
      result$notes[[1L]] <- paste(
        c(
          if (length(fitted) < result$peak_count) {
            "Unfitted peaks retain observed signal areas within their bounds using the specified baseline and trapezoidal integration."
          },
          if (length(fitted) > 0L) {
            "Fitted component areas cover the measured axis and can extend past the listed bounds. A good fit does not prove that the number of peaks is right."
          },
          if (!result$peak_count) "No peaks were detected."
        ),
        collapse = " "
      )
    }
    return(result)
  }

  if (identical(input$operation, "sec")) {
    if (!requireNamespace("measure.sec", quietly = TRUE)) {
      stop("The measure.sec R package is required for SEC analysis.")
    }
    if (
      !all(
        c("mw_col", "mw_scale") %in%
          names(formals(measure.sec::step_sec_mw_averages))
      ) ||
        !all(
          c("mw_col", "mw_scale", "integration_range") %in%
            names(formals(measure.sec::step_sec_mw_distribution))
        )
    ) {
      stop(
        "The installed measure.sec lacks calibrated-curve support; install the corrected development revision."
      )
    }
    method <- input$method
    standards <- data.frame(
      location = vapply(
        method$standards,
        function(s) as.numeric(s$location),
        numeric(1)
      ),
      mw = vapply(
        method$standards,
        function(s) as.numeric(s$molecular_weight_g_mol),
        numeric(1)
      )
    )
    rec <- measure.sec::step_sec_conventional_cal(
      rec,
      measures = "signal",
      standards = standards,
      fit_type = method$fit_type,
      extrapolation = method$extrapolation,
      output_col = "calibrated_mw"
    )
    limits <- if (is.null(method$integration_range)) {
      NULL
    } else {
      as_num(method$integration_range)
    }
    selected <- if (is.null(limits)) {
      rep(TRUE, length(x))
    } else {
      x >= limits[1] & x <= limits[2]
    }
    if (sum(selected & y > 0) < 2) {
      stop(
        "The integration range must contain at least two positive signal points."
      )
    }
    # Without declared limits, integrate where signal rises above noise. An
    # older measure.sec has no noise-aware detector, so it uses the whole trace.
    window_source <- if (!is.null(limits)) {
      "declared"
    } else if (sec_window_supported()) {
      rec <- measure.sec::step_sec_integration_window(rec, measures = "signal")
      "automatic"
    } else {
      "whole_trace"
    }
    curve <- recipes::bake(recipes::prep(rec), new_data = NULL)$calibrated_mw
    has_fit <- !is.null(
      attr(curve, "sec_mw_curve", exact = TRUE)$calibration$covariance
    )
    rec <- measure.sec::step_sec_mw_averages(
      rec,
      measures = "signal",
      integration_range = limits,
      include_uncertainty = has_fit
    )
    rec <- measure.sec::step_sec_mw_distribution(
      rec,
      measures = "signal",
      type = "both",
      n_points = 101L,
      integration_range = limits
    )
    trained <- recipes::prep(rec)
    out <- recipes::bake(trained, new_data = NULL)
    diag <- trained$steps[[1]]$calibration_diagnostics
    if (diag$degrees_of_freedom <= 0) {
      warning(
        "Calibration has no residual degrees of freedom; fit uncertainty cannot be estimated from these standards."
      )
    }
    used <- switch(
      window_source,
      declared = limits,
      automatic = c(
        out$.integration_window[[1]]$start,
        out$.integration_window[[1]]$end
      ),
      whole_trace = range(x)
    )
    uncertainty <- if (has_fit) {
      list(
        kind = "standard",
        degrees_of_freedom = diag$degrees_of_freedom,
        mn_g_mol = out$mw_mn_uncertainty[[1]],
        mw_g_mol = out$mw_mw_uncertainty[[1]],
        mz_g_mol = out$mw_mz_uncertainty[[1]],
        dispersity = out$mw_dispersity_uncertainty[[1]],
        sources = c("calibration fit", "white detector noise")
      )
    }
    differential <- out$signal_differential[[1]]
    cumulative <- out$signal_cumulative[[1]]
    return(list(
      kind = "sec",
      summary = list(
        mn_g_mol = out$mw_mn[[1]],
        mw_g_mol = out$mw_mw[[1]],
        mz_g_mol = out$mw_mz[[1]],
        mp_g_mol = out$mw_mp[[1]],
        dispersity = out$mw_dispersity[[1]]
      ),
      diagnostics = list(
        calibration_range = trained$steps[[1]]$calibration_range,
        r_squared = diag$r_squared,
        rmse_log_mw = diag$rmse_log_mw,
        max_abs_pct_deviation = diag$max_abs_pct_deviation,
        residual_degrees_of_freedom = diag$degrees_of_freedom,
        integration_range = used,
        integration_range_source = window_source,
        uncertainty = uncertainty,
        standard_results = as.data.frame(diag$standard_results)
      ),
      distribution = list(
        log10_mw = differential$location,
        differential = differential$value,
        cumulative = cumulative$value
      ),
      notes = c(
        "Relative SEC calibration depends on the standards and their polymer/solvent applicability.",
        "The supplied signal is assumed proportional to weight concentration and already baseline-corrected.",
        "Uncertainty, when reported, leaves out baseline placement, integration limits, band broadening and polymer mismatch."
      ),
      packages = package_versions(),
      installed_r_code_md5 = package_code_fingerprints(),
      r_version = as.character(getRversion())
    ))
  }
  stop("Unsupported analysis operation.")
}

# Packages may print. Only the JSON result belongs on stdout.
sink(stderr())
result <- tryCatch(
  withCallingHandlers(
    list(ok = TRUE, result = analyze(input)),
    warning = function(w) {
      warning_state$seen <- c(warning_state$seen, conditionMessage(w))
      invokeRestart("muffleWarning")
    }
  ),
  error = function(e) list(ok = FALSE, error = conditionMessage(e))
)
sink()
result$warnings <- unique(warning_state$seen)
cat(
  toJSON(result, auto_unbox = TRUE, null = "null", na = "null", digits = 16),
  "\n"
)
