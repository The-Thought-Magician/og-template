"""Sieve scripts (RFC 5228) read and checked by sieve_parse: each refusal names its reason, and each
script the server runs reads back as the tree it means.
"""

import pytest

from app.mailserver import sieve_parse
from app.mailserver.sieve_parse import SieveError, Tag


def refused(script: str, why: str) -> None:
    with pytest.raises(SieveError, match=why):
        sieve_parse.parse(script)


def test_a_comment_that_is_not_closed_is_refused() -> None:
    refused("keep; /* never closed", "a comment is not closed")


def test_a_closing_brace_with_no_block_is_refused() -> None:
    refused("keep; }", "a } has no { before it")


def test_a_block_that_is_not_closed_is_refused() -> None:
    refused("if true { keep;", "a block is not closed")


def test_a_command_may_not_take_a_block() -> None:
    refused("keep { }", "keep takes no block")


def test_an_if_needs_a_block() -> None:
    refused("if true keep;", "an if needs a { block")


def test_a_second_else_is_refused_as_an_else_with_no_if() -> None:
    refused("if true { keep; } else { keep; } else { keep; }", "else has no if before it")


def test_an_else_block_is_read_as_the_otherwise_branch() -> None:
    nodes = sieve_parse.parse("if false { keep; } else { discard; }")
    otherwise = nodes[0].otherwise
    assert otherwise is not None
    assert [node.name for node in otherwise] == ["discard"]


def test_an_unknown_test_is_refused() -> None:
    refused("if frob { keep; }", "the test frob is not known")


def test_allof_needs_a_list_in_brackets() -> None:
    refused('if allof "x" { keep; }', "allof needs a list of tests in brackets")


def test_a_list_of_tests_that_is_not_closed_is_refused() -> None:
    refused("if allof (true, false { keep; }", "allof list is not closed")


def test_tests_nested_too_deep_are_refused() -> None:
    refused("if " + "not " * 21 + "true { keep; }", "the tests nest too deep")


def test_a_script_with_too_many_commands_is_refused() -> None:
    refused("keep;" * 2001, "the script has too many commands")


def test_a_string_that_is_not_closed_is_refused() -> None:
    refused('keep "abc', "a string is not closed")


def test_a_multi_line_text_must_start_on_a_new_line() -> None:
    refused("reject text: one line", "a multi-line text starts with a line break")


def test_a_multi_line_text_that_is_not_closed_is_refused() -> None:
    refused("reject text:\nnever ends", "a multi-line text is not closed")


def test_dot_stuffed_lines_of_a_multi_line_text_read_back_as_written() -> None:
    nodes = sieve_parse.parse('require "reject";\nreject text:\r\nhi\r\n..x\r\n.\r\n;')
    assert nodes[1].args == ["hi\n.x"]


def test_a_list_of_strings_with_a_number_is_refused() -> None:
    refused(
        'require ["fileinto"];\nif header :is ["a", 5] "x" { keep; }',
        "a list of strings has a value that is not a string",
    )


def test_a_list_of_strings_that_is_not_closed_is_refused() -> None:
    refused('if header :is ["a" "b"] "x" { keep; }', "a list of strings is not closed")


@pytest.mark.parametrize(
    "test",
    [
        'header :is 5 ["subject"] ["Hello"]',
        'address :is 5 "from" "ann@example.com"',
        'envelope :is 5 ["from"] ["ann@example.com"]',
        'header :is "subject" 5 "Hello"',
    ],
)
def test_a_bare_number_in_a_header_address_or_envelope_test_is_refused_at_upload(test: str) -> None:
    refused(f'require ["envelope"];\nif {test} {{ keep; }}', "a number is not allowed")


def test_a_number_with_a_non_ascii_digit_is_refused() -> None:
    refused("if size :over \u00b2 { keep; }", "a number was expected")


def test_a_size_with_a_unit_is_read_as_bytes() -> None:
    nodes = sieve_parse.parse("if size :over 2M { keep; }")
    test = nodes[0].branches[0][0]
    assert test.args == [Tag("over"), 2 * 1024**2]


def test_a_size_needs_over_or_under_and_one_number() -> None:
    refused("if size 10K { keep; }", "size needs :over or :under with one number")


def test_require_must_be_at_the_top_of_the_script() -> None:
    refused(
        'require ["fileinto"];\nif true { require ["fileinto"]; }',
        "require must be at the top of the script",
    )


def test_require_must_come_before_the_other_commands() -> None:
    refused('keep;\nrequire ["fileinto"];', "require must come before the other commands")


def test_a_single_extension_name_may_be_written_without_a_list() -> None:
    nodes = sieve_parse.parse('require "fileinto";\nfileinto "Junk";')
    assert [node.name for node in nodes] == ["require", "fileinto"]


def test_reject_needs_exactly_one_text() -> None:
    refused('require "reject";\nreject "a" "b";', "reject needs one text")


def test_keep_takes_no_arguments() -> None:
    refused('keep "x";', "keep takes no arguments")


def test_a_flag_action_needs_one_list_of_flags() -> None:
    refused('require "imap4flags";\nsetflag;', "setflag needs a list of flags")
    refused('require "imap4flags";\nsetflag "a" "b";', "setflag needs a list of flags")


def test_a_flag_action_with_one_list_is_accepted() -> None:
    nodes = sieve_parse.parse('require "imap4flags";\nsetflag ["\\\\Seen"];')
    assert nodes[1].name == "setflag"


def test_an_envelope_test_needs_the_envelope_extension() -> None:
    refused('if envelope :is "from" "a@b.example" { keep; }', 'envelope needs require "envelope"')


def test_a_match_option_that_is_not_known_is_refused() -> None:
    refused('if header :foo "Subject" "x" { keep; }', "the tag :foo is not supported")


def test_only_one_match_type_may_be_given() -> None:
    refused('if header :is :contains "Subject" "x" { keep; }', "only one match type may be given")


def test_only_one_address_part_may_be_given() -> None:
    refused(
        'require "envelope";\nif envelope :all :domain "from" "x" { keep; }',
        "only one address part may be given",
    )


def test_a_comparator_that_is_not_supported_is_refused() -> None:
    refused(
        'if header :comparator "i;foo" "Subject" "x" { keep; }',
        "the comparator is not supported",
    )


def test_a_header_test_needs_names_and_keys() -> None:
    refused('if header "Subject" { keep; }', "header needs header or envelope names and keys")


def test_exists_takes_one_list_of_header_names() -> None:
    refused('if exists "a" "b" { keep; }', "exists needs one list of header names")


def test_fileinto_takes_no_unknown_option() -> None:
    refused('require "fileinto";\nfileinto :foo "Junk";', "fileinto does not take :foo")


def test_fileinto_needs_exactly_one_folder() -> None:
    refused('require "fileinto";\nfileinto "a" "b";', "fileinto needs one address or folder")


def test_a_supported_comparator_is_accepted() -> None:
    nodes = sieve_parse.parse('if header :comparator "i;octet" "Subject" "x" { keep; }')
    assert nodes[0].branches[0][0].name == "header"
