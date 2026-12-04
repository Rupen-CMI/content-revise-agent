"""Finalize a topic-mode run: checks, the RevampResult and the .docx, the same outputs pipeline.refresh_final gives the section chain."""
import pipeline
from docx_io import output_path_for, write_docx
from pipeline_log import section

from topic_gap.checks import run_topic_checks


def finalize(run, logger) -> "pipeline.RevampResult":
    section(logger, "SOP CHECKS")
    state = run.topic_state or {}
    report_text = run.report.sections.get("live_report_page", "") if run.report else ""
    check_results = run_topic_checks(
        run.title, state.get("title_basis", []), run.sections, run.faq, run.plan_inputs, run.report, run.sponsor,
        state.get("picked", []), report_text=report_text)
    for c in check_results:
        logger.info(("PASS " if c.passed else "FAIL ") + c.name + (f" - {c.detail}" if c.detail else ""))
    result = pipeline.RevampResult(
        run.title, run.sections, run.sponsor, run.report, run.candidates, run.orient, run.selection, run.hits,
        check_results, evidence_citations=list(run.evidence_citations or []), faq=list(run.faq or []))
    output_path = output_path_for(run.filename)
    write_docx(output_path, run.title, run.sections + pipeline.faq_sections(result.faq), result.segments)
    result.output_path = output_path
    logger.info(f"OUTPUT FILE: {output_path}")
    return result
