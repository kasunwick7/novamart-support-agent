"""Reply building, tested on fake responses shaped like real Foundry output."""

from types import SimpleNamespace as NS

from novamart import replies


def citation(filename):
    return NS(type="file_citation", filename=filename, file_id="assistant-x", index=0)


def message(text, annotations=()):
    return NS(type="message", content=[NS(type="output_text", text=text, annotations=list(annotations))])


def search(*queries):
    return NS(type="file_search_call", queries=list(queries), status="completed")


def response(*items):
    # Real responses also hold "reasoning" items; they must be ignored.
    return NS(output=[NS(type="reasoning"), *items])


def found(*filenames):
    return [NS(filename=name, file_id="assistant-x", score=0.5) for name in filenames]


def test_retrieved_files_across_searches_without_duplicates():
    r = response(
        NS(type="file_search_call", queries=["a"], results=found("shipping_faq.docx", "returns_policy.pdf")),
        NS(type="file_search_call", queries=["b"], results=found("returns_policy.pdf")),
        message("x"),
    )
    assert replies.retrieved_files(r) == ["shipping_faq.docx", "returns_policy.pdf"]


def test_retrieved_files_empty_without_results():
    # results is None unless the request asked for it with include=
    assert replies.retrieved_files(response(search("q"), message("x"))) == []


def test_cited_files_in_first_cited_order_without_duplicates():
    r = response(message("x", [citation("b.pdf"), citation("a.pdf"), citation("b.pdf")]))
    assert replies.cited_files(r) == ["b.pdf", "a.pdf"]


def test_other_annotation_types_are_not_citations():
    r = response(message("x", [NS(type="url_citation", filename=None, url="https://x")]))
    assert replies.cited_files(r) == []


def test_file_search_queries_per_call():
    r = response(search("q1", "q2"), message("x"))
    assert replies.file_search_queries(r) == [["q1", "q2"]]


def test_no_file_search_gives_empty_list():
    assert replies.file_search_queries(response(message("Hi"))) == []


def test_reply_text_joins_parts_of_one_message_directly():
    two_parts = NS(
        type="message",
        content=[NS(type="output_text", text="Hello ", annotations=[]), NS(type="output_text", text="there", annotations=[])],
    )
    assert replies.reply_text(response(two_parts)) == "Hello there"


def test_reply_text_separates_messages_with_a_blank_line():
    assert replies.reply_text(response(message("First."), message("Second."))) == "First.\n\nSecond."


def test_cited_answer_ends_with_source_line():
    reply = replies.with_source("Express costs $14.99.", ["shipping_faq.docx"])
    assert reply.splitlines()[-1] == "Source: shipping_faq.docx"


def test_several_cited_files_share_one_source_line():
    reply = replies.with_source("Answer.", ["returns_policy.pdf", "warranty_policy.pdf"])
    assert reply.endswith("Source: returns_policy.pdf, warranty_policy.pdf")


def test_model_written_source_line_is_replaced_by_ours():
    text = "Express costs $14.99.\n\n**Source:** made_up.pdf"
    reply = replies.with_source(text, ["shipping_faq.docx"])
    assert "made_up.pdf" not in reply
    assert reply.endswith("Source: shipping_faq.docx")


def test_model_written_source_list_and_variants_are_removed():
    text = "Answer.\n\nSources:\n- a.pdf\n- b.pdf"
    reply = replies.with_source(text, ["shipping_faq.docx"])
    assert "a.pdf" not in reply and "b.pdf" not in reply
    assert reply == "Answer.\n\nSource: shipping_faq.docx"
    for header in ["Sources used: x.pdf", "References: x.pdf", "**Citations:** x.pdf"]:
        assert "x.pdf" not in replies.with_source(f"Answer.\n{header}", [])


def test_bullet_lists_not_under_a_source_header_are_kept():
    text = "Steps:\n- Log in to My Orders\n- Select Start a return"
    assert replies.with_source(text, []) == text


def test_no_citations_means_no_source_line():
    reply = replies.with_source("Hi, I'm NovaMart's support assistant.", [])
    assert "Source:" not in reply


def test_not_covered_reply_gets_no_source_even_with_citations():
    text = "NovaMart's policy documents don't cover this. Please contact the Help Centre."
    reply = replies.with_source(text, ["returns_policy.pdf", "warranty_policy.pdf", "shipping_faq.docx"])
    assert "Source:" not in reply


def test_not_covered_sentence_matches_curly_apostrophes_and_no_full_stop():
    assert replies.says_not_covered("NovaMart’s policy documents don’t cover this, sorry")
    assert not replies.says_not_covered("Express costs $14.99.")


def test_citation_marker_gaps_are_cleaned():
    text = "Opened laptops have a 15% fee (and drones) .\nWarranty Policy  and FAQ.   \n  - indented item"
    reply = replies.with_source(text, [])
    assert "drones)." in reply
    assert "Policy and FAQ." in reply
    assert "  - indented item" in reply  # leading indentation kept
    assert not any(line.endswith(" ") for line in reply.splitlines())


def test_raw_citation_marker_written_by_the_model_is_removed():
    # From the first evaluation run (refund-earbuds-179, run 1), as the model wrote it.
    text = "For faults reported after 48 hours follow the warranty claim process \ue200filecite\ue202turn0file0\ue202."
    reply = replies.with_source(text, ["returns_policy.pdf"])
    assert reply == "For faults reported after 48 hours follow the warranty claim process.\n\nSource: returns_policy.pdf"


def test_raw_citation_marker_mid_sentence_and_well_formed_variant():
    text = "Returns take 30 days \ue200cite\ue202turn0file1\ue201 and labels cost $7.99."
    assert replies.with_source(text, []) == "Returns take 30 days and labels cost $7.99."


def test_a_word_glued_to_the_end_of_a_marker_is_kept():
    text = "Returns take 30 daysciteturn0file1Labels cost $7.99."
    assert replies.with_source(text, []) == "Returns take 30 daysLabels cost $7.99."


def test_failed_file_searches_counts_only_failed_calls():
    failed = NS(type="file_search_call", queries=["a"], status="failed")
    resp = response(search("x"), failed, failed, message("text"))
    assert replies.failed_file_searches(resp) == 2
    assert replies.failed_file_searches(response(search("x"), message("text"))) == 0
    assert replies.failed_file_searches(NS(output=None)) == 0
