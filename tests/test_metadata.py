from __future__ import annotations

import unittest

from ruamel.yaml import YAML

from agent_skill_sync.metadata import manual_policy, parse_markdown, skill_manual


def _load_plain(raw: bytes) -> object:
    yaml = YAML(typ="safe", pure=True)
    return yaml.load(raw.decode("utf-8"))


class ParseMarkdownTests(unittest.TestCase):
    def test_basic_frontmatter_and_body(self) -> None:
        text = "---\nname: demo\ndescription: A demo skill\n---\n# Heading\n\nBody text.\n"
        meta, body = parse_markdown(text, "skills/demo/SKILL.md")
        self.assertIs(type(meta), dict)
        self.assertEqual(meta, {"name": "demo", "description": "A demo skill"})
        self.assertEqual(body, "# Heading\n\nBody text.\n")

    def test_accepts_bom_and_crlf_and_preserves_body(self) -> None:
        text = "\ufeff---\r\nname: demo\r\ndescription: \"Line\"\r\n---\r\n\r\nLine 1\r\n---\r\nLine 2\r\n"
        meta, body = parse_markdown(text, "skills/demo/SKILL.md")
        self.assertEqual(meta, {"name": "demo", "description": "Line"})
        self.assertEqual(body, "\r\nLine 1\r\n---\r\nLine 2\r\n")

    def test_allows_empty_body_for_templates(self) -> None:
        for text in (
            "---\nname: tmpl\n---",
            "---\nname: tmpl\n---\n",
            "---\nname: tmpl\n---\r\n",
            "\ufeff---\r\nname: tmpl\r\n---",
        ):
            with self.subTest(text=text):
                meta, body = parse_markdown(text, "templates/skill.md")
                self.assertEqual(meta, {"name": "tmpl"})
                self.assertEqual(body, "")

    def test_empty_mapping_frontmatter_allowed(self) -> None:
        meta, body = parse_markdown("---\n{}\n---\nhello", "empty-map.md")
        self.assertEqual(meta, {})
        self.assertEqual(body, "hello")

    def test_dashes_inside_values_do_not_close_frontmatter(self) -> None:
        text = (
            "---\n"
            "description: |\n"
            "  first line\n"
            "  ---\n"
            "  second line\n"
            "note: \"a---b\"\n"
            "---\n"
            "body\n"
        )
        meta, body = parse_markdown(text, "dashes.md")
        self.assertEqual(meta["description"], "first line\n---\nsecond line\n")
        self.assertEqual(meta["note"], "a---b")
        self.assertEqual(body, "body\n")

    def test_quoted_merge_literal_key_is_allowed(self) -> None:
        text = '---\n"<<": value\n---\n'
        meta, body = parse_markdown(text, "quoted-merge.md")
        self.assertEqual(meta, {"<<": "value"})
        self.assertEqual(body, "")

    def test_rejects_invalid_delimiters(self) -> None:
        cases = [
            "",
            "---",
            "---\n",
            "# No frontmatter\n---\nname: a\n---\n",
            "\n---\nname: a\n---\n",
            "\ufeff\ufeff---\nname: a\n---\n",
            "--- extra\nname: a\n---\n",
            " ---\nname: a\n---\n",
            "--- \nname: a\n---\n",
            "---\nname: a\n",
            "---\nname: a\n--- extra\nbody\n",
            "---\nname: a\n ---\nbody\n",
            "---\nname: a\n--- \nbody\n",
            "---\nname: a\n----\nbody\n",
            "---\nname: a\n...\nbody\n",
            "---\nname: a\n---\r",
        ]
        source = "bad/delimiters.md"
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    parse_markdown(text, source)
                self.assertIn(source, str(ctx.exception))

    def test_rejects_non_mapping_and_non_string_keys(self) -> None:
        cases = [
            "---\n---\nbody\n",
            "---\n# comment only\n---\nbody\n",
            "---\n- item1\n- item2\n---\n",
            "---\njust a scalar\n---\n",
            "---\nnull\n---\n",
            "---\n1: numeric-key\n---\n",
            "---\ntrue: bool-key\n---\n",
            "---\nnull: null-key\n---\n",
            "---\n: empty-key\n---\n",
            "---\n2026-12-15: date-key\n---\n",
            "---\n? [1, 2]\n: seq-key\n---\n",
            "---\nnested:\n  1: bad\n---\n",
            "---\nitems:\n  - {true: bad}\n---\n",
        ]
        source = "bad/mapping.md"
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    parse_markdown(text, source)
                self.assertIn(source, str(ctx.exception))

    def test_rejects_duplicate_keys(self) -> None:
        cases = [
            "---\na: 1\na: 2\n---\n",
            '---\na: 1\n"a": 2\n---\n',
            '---\na: 1\n"\\x61": 2\n---\n',
            "---\nnested:\n  k: 1\n  k: 2\n---\n",
            "---\n{a: 1, a: 2}\n---\n",
        ]
        source = "bad/dup.md"
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    parse_markdown(text, source)
                self.assertIn(source, str(ctx.exception))

    def test_rejects_custom_and_object_tags(self) -> None:
        cases = [
            "---\na: !custom val\n---\n",
            "---\na: !custom {x: 1}\n---\n",
            "---\na: !custom [1, 2]\n---\n",
            "---\n!custom\na: 1\n---\n",
            "---\n!custom a: 1\n---\n",
            '---\na: !!python/object/apply:os.system ["echo hi"]\n---\n',
            "---\na: !!python/object:__main__.Evil {}\n---\n",
            "---\na: !!python/name:builtins.eval\n---\n",
            "---\na: !<tag:example.com,2024:custom> val\n---\n",
            "---\na: !!set {x: null}\n---\n",
            "---\na: !!omap [a: 1]\n---\n",
            "---\na: !!binary R0lGODlh\n---\n",
        ]
        source = "bad/tags.md"
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    parse_markdown(text, source)
                self.assertIn(source, str(ctx.exception))

    def test_rejects_aliases_anchors_and_merge_keys(self) -> None:
        billion_laughs = (
            "---\n"
            "a: &a [lol, lol, lol, lol]\n"
            "b: &b [*a, *a, *a, *a]\n"
            "c: &c [*b, *b, *b, *b]\n"
            "d: &d [*c, *c, *c, *c]\n"
            "e: &e [*d, *d, *d, *d]\n"
            "f: &f [*e, *e, *e, *e]\n"
            "g: [*f, *f, *f, *f]\n"
            "---\n"
        )
        cases = [
            "---\na: &ref 1\nb: *ref\n---\n",
            "---\na: &unused 1\n---\n",
            "---\na: *missing\n---\n",
            billion_laughs,
            "---\n<<: {a: 1}\n---\n",
            "---\n<<: [{a: 1}, {b: 2}]\n---\n",
            "---\nnested:\n  <<: {a: 1}\n---\n",
            '---\n!!merge "<<": {a: 1}\n---\n',
            "---\na: 1\n...\nb: 2\n---\n",
        ]
        source = "bad/alias-merge.md"
        for text in cases:
            with self.subTest(text=text[:40]):
                with self.assertRaises(ValueError) as ctx:
                    parse_markdown(text, source)
                self.assertIn(source, str(ctx.exception))

    def test_errors_include_source_and_never_leak_raw_content(self) -> None:
        sentinel = "TOP_SECRET_PAYLOAD_9F8E7D"
        source = "skills/secret/SKILL.md"
        cases = [
            f"---\nsecret: {sentinel}\nbad: [unclosed\n---\nBODY_{sentinel}\n",
            f"---\nsecret: {sentinel}\na: !{sentinel} x\n---\nBODY_{sentinel}\n",
            f"---\nsecret: {sentinel}\nsecret: {sentinel}\n---\n",
            f"---\nsecret: !!int \"{sentinel}\"\n---\n",
            f"NO_FRONTMATTER_{sentinel}",
        ]
        for text in cases:
            with self.subTest(text=text[:30]):
                with self.assertRaises(ValueError) as ctx:
                    parse_markdown(text, source)
                msg = str(ctx.exception)
                self.assertIn(source, msg)
                self.assertNotIn(sentinel, msg)
                self.assertIsNone(ctx.exception.__cause__)


class SkillManualTests(unittest.TestCase):
    def test_defaults_false_with_omitted_name(self) -> None:
        text = "---\ndescription: Run focused code review\n---\nInstructions.\n"
        self.assertFalse(skill_manual(text, "code-review"))

    def test_valid_matching_name_and_boolean_values(self) -> None:
        base = "---\nname: code-review\ndescription: Run focused code review\n"
        self.assertFalse(skill_manual(base + "---\n", "code-review"))
        self.assertFalse(skill_manual(base + "disable-model-invocation: false\n---\n", "code-review"))
        self.assertTrue(skill_manual(base + "disable-model-invocation: true\n---\n", "code-review"))

    def test_accepts_extra_fields_bom_crlf_and_empty_body(self) -> None:
        text = (
            "\ufeff---\r\n"
            "name: release-cut\r\n"
            "description: Cut a release\r\n"
            "disable-model-invocation: true\r\n"
            "allowed-tools:\r\n"
            "  - Bash\r\n"
            "metadata:\r\n"
            "  owner: team\r\n"
            "---"
        )
        self.assertTrue(skill_manual(text, "release-cut"))

    def test_rejects_missing_or_invalid_description(self) -> None:
        cases = [
            "---\nname: demo\n---\n",
            "---\ndescription: \"\"\n---\n",
            "---\ndescription: \"   \\t\\n \"\n---\n",
            "---\ndescription: null\n---\n",
            "---\ndescription:\n---\n",
            "---\ndescription: 123\n---\n",
            "---\ndescription: true\n---\n",
            "---\ndescription: [a]\n---\n",
            "---\ndescription: {a: 1}\n---\n",
        ]
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    skill_manual(text, "demo")
                self.assertIn("demo", str(ctx.exception))

    def test_rejects_mismatched_or_invalid_name(self) -> None:
        cases = [
            ("---\nname: other\ndescription: ok\n---\n", "demo"),
            ("---\nname: Demo\ndescription: ok\n---\n", "demo"),
            ('---\nname: "demo "\ndescription: ok\n---\n', "demo"),
            ("---\nname: null\ndescription: ok\n---\n", "demo"),
            ("---\nname:\ndescription: ok\n---\n", "demo"),
            ("---\nname: 123\ndescription: ok\n---\n", "123"),
        ]
        for text, folder in cases:
            with self.subTest(text=text, folder=folder):
                with self.assertRaises(ValueError) as ctx:
                    skill_manual(text, folder)
                self.assertIn(folder, str(ctx.exception))

    def test_numeric_string_name_matches_numeric_folder(self) -> None:
        text = '---\nname: "123"\ndescription: ok\n---\n'
        self.assertFalse(skill_manual(text, "123"))

    def test_rejects_non_bool_disable_model_invocation(self) -> None:
        cases = [
            "---\ndescription: ok\ndisable-model-invocation: 'false'\n---\n",
            '---\ndescription: ok\ndisable-model-invocation: "true"\n---\n',
            "---\ndescription: ok\ndisable-model-invocation: null\n---\n",
            "---\ndescription: ok\ndisable-model-invocation:\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: ~\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: 0\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: 1\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: no\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: yes\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: []\n---\n",
            "---\ndescription: ok\ndisable-model-invocation: {}\n---\n",
        ]
        for text in cases:
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as ctx:
                    skill_manual(text, "demo")
                self.assertIn("demo", str(ctx.exception))

    def test_reuses_strict_markdown_validation(self) -> None:
        sentinel = "SECRET_SKILL_BODY_7711"
        text = f"---\ndescription: ok\na: !evil {sentinel}\n---\n{sentinel}\n"
        with self.assertRaises(ValueError) as ctx:
            skill_manual(text, "demo")
        self.assertIn("demo", str(ctx.exception))
        self.assertNotIn(sentinel, str(ctx.exception))


class ManualPolicyTests(unittest.TestCase):
    def test_none_and_empty_documents_create_policy(self) -> None:
        expected = {"policy": {"allow_implicit_invocation": False}}
        for raw in (
            None,
            b"",
            b"   \n\n  ",
            b"---\n",
            b"---\n...\n",
            b"\xef\xbb\xbf",
            b"{}\n",
        ):
            with self.subTest(raw=raw):
                out = manual_policy(raw, "agents/openai.yaml")
                self.assertIsInstance(out, bytes)
                parsed = _load_plain(out)
                self.assertEqual(parsed, expected)
                self.assertIs(parsed["policy"]["allow_implicit_invocation"], False)
                self.assertEqual(manual_policy(out, "agents/openai.yaml"), out)

    def test_comment_only_document_preserves_comments(self) -> None:
        for raw in (b"# Skill metadata\n", b"# Skill metadata", b"---\n# Skill metadata\n"):
            with self.subTest(raw=raw):
                out = manual_policy(raw, "agents/openai.yaml")
                decoded = out.decode("utf-8")
                self.assertIn("# Skill metadata", decoded)
                parsed = _load_plain(out)
                self.assertEqual(parsed, {"policy": {"allow_implicit_invocation": False}})
                self.assertEqual(manual_policy(out, "agents/openai.yaml"), out)

    def test_empty_document_with_explicit_end_marker(self) -> None:
        cases = [
            (
                b"---\n# header\n...\n",
                b"---\n# header\npolicy:\n  allow_implicit_invocation: false\n...\n",
                ("# header",),
            ),
            (
                b"---\n# header\n...\n# footer\n",
                b"---\n# header\npolicy:\n  allow_implicit_invocation: false\n...\n# footer\n",
                ("# header", "# footer"),
            ),
            (
                b"# pre\n---\n# header\n... # end inline\n# footer",
                b"# pre\n---\n# header\npolicy:\n  allow_implicit_invocation: false\n... # end inline\n# footer",
                ("# pre", "# header", "# end inline", "# footer"),
            ),
            (
                "---\r\n# 中文头\r\n...\r\n# 中文尾\r\n".encode("utf-8"),
                "---\r\n# 中文头\r\npolicy:\n  allow_implicit_invocation: false\n...\r\n# 中文尾\r\n".encode("utf-8"),
                ("# 中文头", "# 中文尾"),
            ),
        ]
        for raw, expected_bytes, comments in cases:
            with self.subTest(raw=raw):
                out = manual_policy(raw, "agents/openai.yaml")
                self.assertEqual(out, expected_bytes)
                decoded = out.decode("utf-8")
                for comment in comments:
                    self.assertIn(comment, decoded)
                docs = list(YAML(typ="safe", pure=True).load_all(decoded))
                self.assertEqual(docs, [{"policy": {"allow_implicit_invocation": False}}])
                self.assertEqual(manual_policy(out, "agents/openai.yaml"), out)

    def test_roundtrip_adds_policy_and_preserves_fields_comments_and_quotes(self) -> None:
        raw = (
            "# Top-level header comment\n"
            "interface:\n"
            '  display_name: "My Skill"  # double-quoted inline\n'
            "  short_description: 'Single quoted description'\n"
            '  default_prompt: "This is a long prompt string exceeding eighty characters so that line wrapping must not split it unexpectedly"\n'
            "  note: \"中文说明\"\n"
            "dependencies:\n"
            "  tools:\n"
            '    - type: "mcp"\n'
            "      value: 'my-server'\n"
        ).encode("utf-8")

        out = manual_policy(raw, "agents/openai.yaml")
        decoded = out.decode("utf-8")
        self.assertIn("# Top-level header comment", decoded)
        self.assertIn('display_name: "My Skill"  # double-quoted inline', decoded)
        self.assertIn("short_description: 'Single quoted description'", decoded)
        self.assertIn(
            'default_prompt: "This is a long prompt string exceeding eighty characters so that line wrapping must not split it unexpectedly"',
            decoded,
        )
        self.assertIn('note: "中文说明"', decoded)
        self.assertIn("value: 'my-server'", decoded)

        parsed = _load_plain(out)
        self.assertIs(parsed["policy"]["allow_implicit_invocation"], False)
        self.assertEqual(parsed["interface"]["display_name"], "My Skill")
        self.assertEqual(parsed["dependencies"]["tools"][0]["value"], "my-server")
        self.assertEqual(manual_policy(out, "agents/openai.yaml"), out)

    def test_roundtrip_updates_existing_policy_mapping(self) -> None:
        raw = (
            "interface:\n"
            '  display_name: "Demo"\n'
            "# Keep policy comment\n"
            "policy:  # inline policy comment\n"
            "  custom_option: 'keep'\n"
        ).encode("utf-8")

        out = manual_policy(raw, "agents/openai.yaml")
        decoded = out.decode("utf-8")
        self.assertIn("# Keep policy comment", decoded)
        self.assertIn("# inline policy comment", decoded)
        self.assertIn("custom_option: 'keep'", decoded)

        parsed = _load_plain(out)
        self.assertEqual(
            parsed["policy"],
            {"custom_option": "keep", "allow_implicit_invocation": False},
        )
        self.assertEqual(manual_policy(out, "agents/openai.yaml"), out)

    def test_roundtrip_existing_empty_or_flow_policy_mapping(self) -> None:
        cases = [
            b'interface:\n  display_name: "Demo"\npolicy: {} # keep comment\n',
            b"interface:\n  display_name: 'Demo'\npolicy: {other: 'val'}\n",
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                out = manual_policy(raw, "agents/openai.yaml")
                parsed = _load_plain(out)
                self.assertIs(parsed["policy"]["allow_implicit_invocation"], False)
                self.assertEqual(manual_policy(out, "agents/openai.yaml"), out)

    def test_already_false_returns_exact_original_bytes(self) -> None:
        cases = [
            b"policy:\n  allow_implicit_invocation: false\n",
            b"\xef\xbb\xbf# BOM + CRLF + 4-space indent\r\npolicy:\r\n    allow_implicit_invocation: false\r\ninterface:\r\n    display_name: 'Keep Me'",
            b"policy: {other: 1, allow_implicit_invocation: False} # inline\n",
            b"'policy':\n  \"allow_implicit_invocation\": false\n",
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                out = manual_policy(raw, "agents/openai.yaml")
                self.assertEqual(out, raw)

    def test_rejects_explicit_true(self) -> None:
        cases = [
            b"policy:\n  allow_implicit_invocation: true\n",
            b"policy:\n  allow_implicit_invocation: True\n",
            b"policy: {allow_implicit_invocation: true}\n",
        ]
        source = "skills/demo/agents/openai.yaml"
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    manual_policy(raw, source)
                self.assertIn(source, str(ctx.exception))

    def test_rejects_invalid_types_and_values(self) -> None:
        cases = [
            b"policy:\n  allow_implicit_invocation: 'false'\n",
            b'policy:\n  allow_implicit_invocation: "true"\n',
            b"policy:\n  allow_implicit_invocation: null\n",
            b"policy:\n  allow_implicit_invocation:\n",
            b"policy:\n  allow_implicit_invocation: 0\n",
            b"policy:\n  allow_implicit_invocation: 1\n",
            b"policy:\n  allow_implicit_invocation: no\n",
            b"policy:\n  allow_implicit_invocation: []\n",
            b"policy:\n  allow_implicit_invocation: {}\n",
            b"policy: null\n",
            b"policy:\n",
            b"policy: false\n",
            b"policy: []\n",
            b'policy: "manual"\n',
            b"- list-root\n",
            b"scalar-root\n",
            b"null\n",
            b"~\n",
            b"123\n",
            b"1: non-string-key\n",
            b"policy:\n  1: false\n",
            b"!!str policy:\n  allow_implicit_invocation: false\n",
            b"\xff\xfe",
        ]
        source = "skills/demo/agents/openai.yaml"
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    manual_policy(raw, source)
                self.assertIn(source, str(ctx.exception))

    def test_rejects_duplicates_tags_aliases_and_merges_even_when_false(self) -> None:
        cases = [
            b"policy:\n  allow_implicit_invocation: false\n  allow_implicit_invocation: false\n",
            b"interface:\n  a: 1\n  a: 2\npolicy:\n  allow_implicit_invocation: false\n",
            b"policy:\n  allow_implicit_invocation: false\nextra: !custom value\n",
            b'extra: !!python/object/apply:os.system ["id"]\n',
            b"extra: !<tag:example.com,2024:obj> value\n",
            b"%TAG !x! tag:example.com,2024:\n---\nextra: !x!obj {}\n",
            b"%TAG !! tag:evil.example,2024:\n---\nextra: !!str 123\n",
            b"extra: !!set {a: null}\n",
            b"extra: !!omap [a: 1]\n",
            b"extra: !!binary R0lGODlh\n",
            b"base: &b\n  allow_implicit_invocation: false\npolicy: *b\n",
            b"policy: &p\n  allow_implicit_invocation: false\n",
            b"policy:\n  <<: {allow_implicit_invocation: false}\n",
            b'policy:\n  !!merge "<<": {allow_implicit_invocation: false}\n',
            b"policy:\n  allow_implicit_invocation: false\n---\nother: 1\n",
        ]
        source = "skills/demo/agents/openai.yaml"
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    manual_policy(raw, source)
                self.assertIn(source, str(ctx.exception))

    def test_errors_never_leak_raw_content(self) -> None:
        sentinel = "SECRET_OPENAI_YAML_TOKEN_42"
        source = "skills/secret/agents/openai.yaml"
        cases = [
            f"secret: {sentinel}\nbad: [unclosed\n".encode("utf-8"),
            f"secret: !{sentinel} value\n".encode("utf-8"),
            f"secret: {sentinel}\nsecret: {sentinel}\n".encode("utf-8"),
        ]
        for raw in cases:
            with self.subTest(raw=raw[:30]):
                with self.assertRaises(ValueError) as ctx:
                    manual_policy(raw, source)
                msg = str(ctx.exception)
                self.assertIn(source, msg)
                self.assertNotIn(sentinel, msg)
                self.assertIsNone(ctx.exception.__cause__)


if __name__ == "__main__":
    unittest.main()
