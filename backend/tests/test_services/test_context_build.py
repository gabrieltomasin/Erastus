from types import SimpleNamespace

from app.services.context import build_prompt_context


def _campaign(**kwargs):
    defaults = {
        "general_context": None,
        "glossary": None,
        "recap": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


class TestBuildPromptContext:
    def test_none_campaign_gives_none(self):
        assert build_prompt_context(None) is None

    def test_empty_campaign_gives_none(self):
        assert build_prompt_context(_campaign()) is None

    def test_blank_strings_are_skipped(self):
        assert build_prompt_context(_campaign(general_context="  ", glossary="\n")) is None

    def test_manual_context_only(self):
        out = build_prompt_context(_campaign(general_context="Grupo busca o templo."))
        assert out == "Grupo busca o templo."

    def test_glossary_is_labelled(self):
        out = build_prompt_context(_campaign(glossary="Kaelthar - paladino"))
        assert "Glossário da campanha" in out
        assert "Kaelthar - paladino" in out

    def test_recap_is_labelled(self):
        out = build_prompt_context(_campaign(recap="O grupo acampou perto da mina."))
        assert "Recap das sessões anteriores" in out
        assert "O grupo acampou perto da mina." in out

    def test_all_parts_combined_with_blank_lines(self):
        out = build_prompt_context(
            _campaign(
                general_context="Contexto manual.",
                glossary="Kaelthar - paladino",
                recap="Resumo ate agora.",
            )
        )
        assert out.index("Contexto manual.") < out.index("Glossário") < out.index("Recap")
        assert "\n\n" in out
