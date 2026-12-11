# Read-only paired audit using the installed, published no-GWR PACNI model.
# Load each reconstruction individually: do not rely on identical stats row order.
canonical <- function(x) gsub("Proper", "", gsub("[-.]", "", x))
normalize_features <- function(df) {
  stopifnot(nrow(df) == 1L, "ID" %in% names(df))
  names(df) <- canonical(names(df))
  if (anyDuplicated(names(df))) stop("Duplicate normalized feature names")
  df
}

audit_pair <- function(native, variant, coefs) {
  a <- normalize_features(native)
  b <- normalize_features(variant)
  if (!setequal(names(a), names(b))) stop("Different regional feature sets")
  coefs <- coefs[order(names(coefs))]
  if (!grepl("intercept", names(coefs)[1L], ignore.case=TRUE)) stop("Unexpected intercept")
  names(coefs) <- gsub("[-.]", "", names(coefs))
  if (anyDuplicated(names(coefs)) || any(!is.finite(as.numeric(coefs)))) stop("Invalid coefficients")
  keys <- setdiff(names(a), "ID")
  model_keys <- names(coefs)[-1L]
  if (!all(model_keys %in% keys)) stop("Model feature missing")
  weights <- as.numeric(coefs[match(keys, names(coefs))])
  included <- keys %in% model_keys
  weights[!included] <- 0
  av <- vapply(a[keys], function(x) as.numeric(x[[1L]]), numeric(1))
  bv <- vapply(b[keys], function(x) as.numeric(x[[1L]]), numeric(1))
  active <- weights != 0
  if (any(!is.finite(av[active])) || any(!is.finite(bv[active]))) stop("Invalid weighted feature")
  delta <- bv - av
  contribution <- numeric(length(keys))
  contribution[active] <- delta[active] * weights[active]
  pct <- ifelse(is.finite(av) & av != 0, 100 * delta / abs(av), NA_real_)
  group <- ifelse(startsWith(keys,"CT_"),"Cortical thickness",
           ifelse(startsWith(keys,"SA_"),"Cortical surface area",
           ifelse(startsWith(keys,"GMV_"),"Cortical gray volume","Subcortical/other volume")))
  unit <- ifelse(startsWith(keys,"CT_"),"mm",ifelse(startsWith(keys,"SA_"),"mm2","mm3"))
  data.frame(feature=keys, group=group, unit=unit,
             native=unname(av), variant=unname(bv), delta=unname(delta),
             pct_delta=unname(pct), model_feature=included, weight=weights,
             pacni_delta=unname(contribution), stringsAsFactors=FALSE)
}

read_etiv <- function(fsdir, id) {
  lines <- readLines(file.path(fsdir,id,"stats","aseg.stats"), warn=FALSE)
  line <- grep("^# Measure EstimatedTotalIntraCranialVol, *eTIV,",lines,value=TRUE)
  if(length(line)!=1L) return(NA_real_)
  val <- suppressWarnings(as.numeric(trimws(strsplit(line,",",fixed=TRUE)[[1L]][4L])))
  if(length(val)==1L && is.finite(val) && val>0) val else NA_real_
}

audit_main <- function(args) {
  if(length(args)!=2L) stop("Usage: compare_morphometry.R /subjects /results")
  suppressPackageStartupMessages(library(DunedinPACNI))
  fsdir <- args[[1L]]
  out <- args[[2L]]
  ids <- read.csv(file.path(out,"sublist.csv"), colClasses="character")$ID
  if(length(ids)<2L || anyNA(ids) || anyDuplicated(ids) ||
     !all(grepl("^pacni_[A-Za-z0-9_]+$",ids))) stop("Invalid subject IDs")
  if(!all(startsWith(ids[-1L],paste0(ids[1L],"_synthsr_"))) ||
     !all(grepl("^[0-9a-f]{8}$",substring(ids[-1L],nchar(ids[1L])+10L))))
    stop("Variants must belong to the same MRI")
  env <- new.env()
  data("coefs_dk", package="DunedinPACNI", envir=env)
  coefs <- env$coefs_dk
  inputs <- lapply(seq_along(ids), function(i) {
    id <- ids[[i]]
    if(!file.exists(file.path(fsdir,id,"scripts","recon-all.done"))) stop("Incomplete reconstruction: ",id)
    folder <- file.path(out,paste0("official-",i))
    dir.create(folder)
    sublist <- file.path(folder,"sublist.csv")
    write.csv(data.frame(ID=id),sublist,row.names=FALSE)
    df <- LoadFreeSurferStats(fsdir,sublist,missing_gwr=TRUE)
    if(nrow(df)!=1L || df$ID[[1L]]!=id) stop("Subject mismatch")
    score <- ExportDunedinPACNI(df,folder,missing_gwr=TRUE)
    list(df=df,pacni=score$pacni[[1L]],etiv=read_etiv(fsdir,id))
  })
  a <- inputs[[1L]]
  rows <- list()
  groups <- list()
  totals <- list()
  top <- list()
  for(i in 2:length(ids)) {
    b <- inputs[[i]]
    f <- audit_pair(a$df,b$df,coefs)
    delta <- b$pacni-a$pacni
    if(!isTRUE(all.equal(sum(f$pacni_delta),delta,tolerance=1e-8)))
      stop("Coefficient attribution does not reproduce official PACNI difference")
    f$variant_id <- ids[[i]]
    f$native_id <- ids[[1L]]
    f <- f[order(-abs(f$pacni_delta),f$feature),]
    rows[[i-1L]] <- f
    top[[i-1L]] <- head(f[f$weight!=0,],15L)
    groups[[i-1L]] <- do.call(rbind,lapply(split(f,f$group),function(g) {
      ok <- is.finite(g$pct_delta)
      data.frame(variant_id=ids[[i]],group=g$group[[1L]],unit=g$unit[[1L]],
        regions=nrow(g),pct_defined=sum(ok),
        median_abs_pct=if(any(ok)) median(abs(g$pct_delta[ok])) else NA_real_,
        mean_abs_delta=if(any(is.finite(g$delta))) mean(abs(g$delta[is.finite(g$delta)])) else NA_real_,
        signed_pacni_delta=sum(g$pacni_delta),absolute_pacni_delta=sum(abs(g$pacni_delta)))
    }))
    totals[[i-1L]] <- data.frame(native_id=ids[[1L]],variant_id=ids[[i]],
      native_pacni=a$pacni,variant_pacni=b$pacni,delta_pacni=delta,
      contribution_sum=sum(f$pacni_delta),closure_error=sum(f$pacni_delta)-delta,
      native_etiv_mm3=a$etiv,variant_etiv_mm3=b$etiv,etiv_delta_mm3=b$etiv-a$etiv)
  }
  write.csv(do.call(rbind,rows),file.path(out,"feature_deltas.csv"),row.names=FALSE)
  write.csv(do.call(rbind,groups),file.path(out,"group_summary.csv"),row.names=FALSE)
  write.csv(do.call(rbind,totals),file.path(out,"summary.csv"),row.names=FALSE)
  write.csv(do.call(rbind,top),file.path(out,"top_contributions.csv"),row.names=FALSE)
  report <- capture.output({
    cat("Paired morphometry audit (research only; no GWR; same-study native reference)\n")
    cat("Recomputed from existing stats; no MRI reconstruction. No visual QC.\n")
    for(i in seq_along(totals)) {
      print(totals[[i]],row.names=FALSE)
      print(groups[[i]][,setdiff(names(groups[[i]]),"variant_id")],row.names=FALSE)
      print(top[[i]][,c("feature","unit","native","variant","pct_delta","pacni_delta")],row.names=FALSE)
    }
    cat("Signed contributions sum to score delta; not causal or clinical evidence.\n")
  })
  writeLines(report,file.path(out,"report.txt"))
  cat(paste(report,collapse="\n"),"\n")
}
if(sys.nframe()==0L) audit_main(commandArgs(trailingOnly=TRUE))
