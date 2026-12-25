# ops_ingest tests

Status: current.

One test per failure mode. The list comes first; each row names the test that guards it. Fixtures in
`fixtures/` are built by `fixtures/build_fixtures.py` (a two-page PDF with a ruled table, an image-only
PDF, a DOCX with nested headings and a table, an XLSX fee schedule, an HTML help page with navigation,
cookie banner, sidebar and footer).

```bash
uv sync --extra ocr     # OCR tests need the tesseract binary on PATH as well
uv run pytest
```

## Parsing

| # | Failure mode | Test |
|---|---|---|
| P3 | OCR is requested but not installed, and the page is indexed as empty | `test_parsers.py::test_ocr_requested_but_missing_fails_loudly` |
| P4 | A PDF table loses its header row | `test_parsers.py::test_pdf_table_keeps_headers_and_caption` |
| P5 | A PDF table's cells are also read as prose, so they are indexed twice | `test_parsers.py::test_pdf_table_cells_not_repeated_as_prose` |
| P6 | Page numbers are lost, so citations cannot name a page | `test_parsers.py::test_pdf_sections_carry_page_numbers` |
| P7 | A DOCX table leaves its section, or nested headings lose their path | `test_parsers.py::test_docx_heading_path_and_table_placement` |
| P8 | XLSX headers are lost or numbers change form (`5.0` for `5`) | `test_parsers.py::test_xlsx_headers_and_cell_values` |
| P9 | `clean` leaves navigation, cookie banner, sidebar, footer or script text | `test_parsers.py::test_html_clean_removes_page_furniture` |
| P10 | `clean` removes real content whose class contains a boilerplate substring (`lead` contains `ad`) | `test_parsers.py::test_html_clean_keeps_content_with_lookalike_classes` |
| P11 | A file over 50 MB is parsed instead of failing with `too_large` | `test_parsers.py::test_oversized_file_is_refused` |
| P12 | A cell merged down or across leaves the rows after it short, so a value sits under the wrong heading | `test_parsers.py::test_html_merged_cells_leave_every_value_under_its_own_column` |
| P13 | A table inside a layout table is read twice, as itself and as cells of the outer table | `test_parsers.py::test_html_table_inside_a_layout_table_is_read_once_with_only_its_own_rows` |
| P14 | Numbered steps lose their numbers and sub-items are joined into their parent | `test_parsers.py::test_html_numbered_steps_keep_their_numbers_and_sub_items_stay_on_their_own_lines` |
| P15 | A table in a list item becomes one run of text | `test_parsers.py::test_html_table_inside_a_list_item_is_read_as_a_table` |
| P16 | Markdown list items are joined, an underlined heading stays text, or a `#` comment in a code block opens a section | `test_parsers.py::test_markdown_list_items_underlined_headings_and_code_blocks_keep_their_shape` |
| P17 | A heading, list or table inside `<details>`, `<fieldset>` or a custom element is read as one run of words | `test_parsers.py::test_html_headings_lists_and_tables_inside_folding_grouping_and_custom_elements_keep_their_shape` |
| P18 | A page in the character set it declares is read as Latin-1, so its accented letters change | `test_parsers.py::test_html_in_the_character_set_the_page_declares_keeps_its_words` |
| P19 | A Windows text file loses its curly quotes and euro sign | `test_parsers.py::test_text_file_saved_by_a_windows_editor_keeps_its_quotes_and_currency_sign` |
| P20 | Bytes that are not text are indexed as noise under a text file's name | `test_parsers.py::test_file_whose_bytes_are_not_text_in_any_character_set_is_refused_with_the_reason` |

## Reading

Fixtures added for reading: a page half text and half picture, a text page with a small picture, a fillable form, a
PNG scan and a two-page TIFF scan, all of a made-up enrolment form.

| # | Failure mode | Test |
|---|---|---|
| R1 | A scanned PDF reads empty, or its OCR words carry no confidence | `test_reading.py::test_scanned_pdf_is_read_by_ocr_with_word_confidence` |
| R2 | The picture half of a mixed page is never read, because the page has some text | `test_reading.py::test_picture_half_of_a_mixed_page_is_read` |
| R3 | A logo-sized picture starts OCR, or a file needing no OCR fails without Tesseract | `test_reading.py::test_small_picture_does_not_start_ocr` |
| R4 | A scan with OCR off reads as an empty page instead of an unread one with its reason | `test_reading.py::test_scan_with_ocr_off_is_listed_unread` |
| R5 | `always` keeps a bad text layer, or a page's low-confidence share is wrong | `test_reading.py::test_always_ocrs_a_text_page_and_reports_low_confidence` |
| R6 | A scan carrying its own OCR text layer is read twice | `test_reading.py::test_text_layer_over_a_scan_is_not_read_twice` |
| R7 | Values typed into a fillable form are missed, since they are not in the text layer | `test_reading.py::test_form_values_are_read_from_the_form_dictionary` |
| R8 | Form values do not reach search | `test_reading.py::test_form_fields_are_searchable_after_splitting` |
| R9 | A PNG or TIFF scan is refused, or a TIFF's later frames are lost | `test_reading.py::test_image_files_are_read_one_page_per_frame` |
| R10 | A file over 2,000 pages is read part way instead of failing with `too_many_pages` | `test_reading.py::test_file_over_the_page_limit_is_refused` |
| R11 | OCR needed but not installed reads the page as empty | `test_reading.py::test_ocr_needed_but_missing_fails_loudly` |
| R12 | A format with no reader, a broken file, or an old format (.ppt, .xls, Keynote) fails without a reason code, or without saying which format to re-save as | `test_reading.py::test_file_without_a_reader_fails_with_a_reason` |
| R22 | A deck's slide text, notes, table or chart is lost or lands on another slide's page | `test_pptx.py::test_slides_read_in_order_with_notes_tables_and_charts` |
| R23 | A slide with only a picture fails the deck or vanishes, so later slide numbers shift | `test_pptx.py::test_a_picture_only_slide_is_an_empty_page_in_its_place` |
| R13 | Splitting a DOCX, XLSX or HTML reading loses section paths, paragraph breaks or tables, or invents page numbers | `test_reading.py::test_reading_splits_the_same_as_the_parser` |
| R15 | A PDF splits into other section paths, paragraph breaks, tables or pages than the parser gave before PDFs moved onto the reader | `test_reading.py::test_pdf_splits_into_the_sections_the_parser_gave` |
| R16 | A huge image, a decompression bomb or a poster-sized page exhausts memory | `test_reading.py::test_decompression_bomb_image_is_refused_before_decoding`, `test_reading.py::test_huge_pdf_page_is_drawn_at_a_bounded_size` |
| R17 | A form whose fields loop never finishes reading | `test_reading.py::test_form_field_tree_with_a_cycle_is_read_once` |
| R18 | A truncated image raises out of the read instead of failing its page | `test_reading.py::test_corrupt_image_fails_its_page_with_a_reason` |
| R14 | A page read on its own after a restart gets other heading levels than in a whole read | `test_reading.py::test_page_read_on_its_own_matches_a_whole_read` |
| R19 | HTML furniture is lost from the reading, so a cleaning change has to read the page again | `test_reading_marks.py::test_the_reading_keeps_furniture_marked_so_cleaning_needs_no_second_read` |
| R20 | Furniture is left in after cleaning, or text outside the main element stays with "main content only" | `test_reading_marks.py::test_cleaning_drops_furniture_and_keeps_the_main_content` |
| R21 | "Main content only" empties a page with no main element | `test_reading_marks.py::test_main_content_only_keeps_a_page_with_no_main_element_whole` |
| R22 | A docs layout named for its sidebar is read as furniture, with the article inside it | `test_reading_marks.py::test_a_layout_named_for_its_sidebar_still_keeps_its_article` |
| R23 | A form that wraps the whole page is read as furniture, so the page is cleaned to nothing | `test_reading_marks.py::test_a_form_that_wraps_the_page_keeps_its_text_and_a_small_search_form_is_still_dropped` |
| R24 | A short article beside the page's text is taken for the page by "main content only" | `test_reading_marks.py::test_main_content_only_keeps_the_page_when_its_one_article_is_a_small_part_of_it` |
| R25 | A section of the main content is dropped for one furniture word in its class or id | `test_reading_marks.py::test_a_section_of_the_main_content_named_menu_or_cookie_keeps_its_text` |
| R26 | A file that is not text fails the reading with an error that carries no code | `test_reading.py::test_bytes_that_are_not_text_under_a_text_name_fail_the_reading_with_a_code` |
| R27 | A list item that is page furniture is not marked, because the list is marked once | `test_reading_marks.py::test_a_list_item_that_is_page_furniture_is_marked_alone` |

## Splitting

| # | Failure mode | Test |
|---|---|---|
| S1 | A chunk exceeds `size` when one sentence is longer than `size` | `test_split.py::test_no_chunk_exceeds_size_with_overlong_sentence` |
| S2 | `fixed` windows exceed `size` or do not overlap by `overlap` | `test_split.py::test_fixed_windows_respect_size_and_overlap` |
| S3 | Overlap duplicates headings, or the context header lands in the returned text | `test_split.py::test_context_header_once_per_chunk_with_overlap` |
| S4 | `parent_child` returns the child instead of the parent | `test_split.py::test_parent_child_returns_parent` |
| S5 | Invalid settings are accepted (two splitters, `parent_child` with `fixed`, size bounds, two key columns) | `test_split.py::test_invalid_settings_refused` |
| S6 | `table_rows` drops the key column, indexes metadata columns or keeps ignored ones | `test_split.py::test_table_rows_column_roles_and_key` |
| S7 | A band column is not parsed into a numeric range | `test_split.py::test_table_rows_parses_bands` |
| S8 | `table_rows` on a document with no tables produces nothing | `test_split.py::test_table_rows_without_tables_falls_back` |
| S9 | `faq` calls a model directly instead of the `ModelClient` protocol | `test_split.py::test_faq_goes_through_model_client_only` |
| S10 | An AI step runs in a sync before the knowledge owner approves it | `test_split.py::test_ai_step_waits_for_approval` |
| S11 | A topic reply that drops or reorders sections loses content | `test_split.py::test_topic_reply_cannot_drop_sections` |
| S12 | A change to page furniture alone changes the content digest and creates a version | `test_split.py::test_furniture_change_keeps_digest` |
| S13 | A PDF table does not reach `table_rows` with its headers (parser and splitter unwired) | `test_split.py::test_pdf_to_row_chunks_end_to_end` |
| S14 | A default document keeps a table in one text piece, its text outside tables changes, or a document with no table prints a table note | `test_split.py::test_a_default_document_splits_its_table_into_row_pieces_and_leaves_its_text_alone` |
| S15 | A blank, repeated or missing header, or a row longer than its headers, merges or drops cells | `test_split.py::test_a_table_keeps_every_cell_when_its_headers_are_blank_repeated_or_missing_or_a_row_is_longer` |
| S16 | A table's caption is not searchable on its rows, or leaks into the text an answer cites | `test_split.py::test_a_tables_caption_is_searchable_on_each_of_its_rows` |
| S17 | A one-column or one-row table reaches neither the rows nor the text | `test_split.py::test_a_table_too_small_to_look_up_stays_in_the_text_beside_one_that_becomes_rows` |
| S18 | A rows-only source turns a small table into pipe text, indexing its ignored columns and printing the no-tables note | `test_split.py::test_a_rows_only_source_splits_every_table_into_rows_however_small` |
| S19 | Row pieces are numbered before text, so a long table fills the pieces a document card reads | `test_split.py::test_a_documents_text_pieces_come_before_its_row_pieces` |
| S20 | A long spreadsheet or export becomes a piece per row beside a text splitter, multiplying a source's pieces, embeddings and rebuild cost | `test_split.py::test_a_table_over_the_row_limit_stays_text_beside_a_splitter_but_is_rows_for_a_rows_only_source` |
| S21 | `clean` drops a sentence that opens like a boilerplate line | `test_clean.py::test_a_sentence_that_opens_like_boilerplate_is_kept_and_a_bare_boilerplate_line_is_dropped` |
| S22 | `clean` removes the text between a less-than and a greater-than sign as a tag | `test_clean.py::test_text_between_comparison_signs_is_kept_and_a_leftover_tag_is_removed` |
| S23 | `clean` keeps a share or subscribe line that is one item of a list | `test_clean.py::test_a_boilerplate_line_inside_a_list_is_dropped_and_the_other_items_stay` |
| S24 | A `fixed` window that runs over a heading indexes neither heading's words, so a question worded like a heading finds no passage | `test_split.py::test_a_fixed_window_across_two_headings_holds_each_headings_words` |

## Metadata, dedupe, versions, rules

| # | Failure mode | Test |
|---|---|---|
| M1 | A held item (required key missing or blank) still emits chunks | `test_metadata.py::test_held_item_emits_no_chunks` |
| M2 | A key only one knowledge base requires holds the item in every knowledge base | `test_metadata.py::test_kb_only_key_holds_that_kb_only` |
| M3 | `ai:` is accepted for department, sensitivity or owner | `test_metadata.py::test_ai_mapping_refused_for_trust_keys` |
| M4 | A mapping lowers the item's sensitivity | `test_metadata.py::test_mapping_cannot_lower_sensitivity` |
| D1 | Identical content across sources is indexed twice | `test_dedupe.py::test_identical_content_shares_units` |
| D2 | Duplicates in different permission scopes are merged, hiding content from people entitled to one | `test_dedupe.py::test_permission_scopes_not_merged` |
| D3 | Whitespace or invisible characters change the digest, or a real edit does not | `test_dedupe.py::test_digest_normalisation` |
| D4 | A later effective date does not supersede when versions arrive out of order | `test_dedupe.py::test_later_effective_date_supersedes` |
| D5 | A future-dated version is served as current | `test_dedupe.py::test_future_version_is_scheduled` |
| D6 | An unresolved `supersedes` is accepted | `test_dedupe.py::test_unresolved_supersedes_raises` |
| R1 | An exclude rule is not applied, or the decision does not name it | `test_rules.py::test_exclude_rule_applied_and_named` |
| R2 | With include rules, an item matching none is still included | `test_rules.py::test_include_rules_require_a_match` |
| R3 | An include rule overrides an exclude rule | `test_rules.py::test_exclude_wins_over_include` |
| R4 | `*` in a path glob crosses folders | `test_rules.py::test_single_star_stays_in_folder` |
| R5 | Title, MIME, modified-after or size-under rules are ignored or mis-parsed | `test_rules.py::test_rule_fields` |
| R6 | An exclude rule with an empty value matches every item, so a sync removes every document | `test_rules.py::test_an_exclude_rule_with_no_title_words_matches_no_document` |
| R7 | An include rule with an empty value matches no item, so every item matches no include rule and a sync removes every document | `test_rules.py::test_an_include_rule_with_no_title_words_leaves_every_document_in` |

## Seen failing

Each test below was run against a deliberately broken implementation, seen failing for the stated
reason, and the code restored. S1 and P10 were broken by restoring the earlier implementation's
behaviour.

| Test | Broken by | Failure seen |
|---|---|---|
| S1 | Packing whole sentences without cutting an over-long one | `assert 257 <= 100` (chunk tokens against `size`) |
| P10 | Matching boilerplate classes by substring | the `lead` paragraph was missing from the cleaned text |
| S3 | Adding the context header to the returned text | `'Fees' is contained here: Card policy > Fees` |
| S4 | Returning the first child as the chunk text | parent text differed from the full section |
| S9 | A provider import in `strategies/faq.py` | `assert ['…/strategies/faq.py'] == []` |
| S10 | Running AI steps without approval | `assert [ModelCall(…)] == []` |
| R5 | (found by the test, not seeded) the console's `modifiedAfter` and `sizeUnder` values were rejected | pydantic `literal_error`; the model now accepts both spellings |
