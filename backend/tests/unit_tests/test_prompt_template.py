from src.translation.prompt_template import PROMPT_TEMPLATE


def test_values_fill_the_template_unchanged():
    prompt = PROMPT_TEMPLATE.format(
        glossary="disease: blast = bệnh đạo ôn", example_question="Bệnh gì?", text="Keep {glossary} as it is."
    )

    assert prompt.endswith(
        "# Glossary\n\ndisease: blast = bệnh đạo ôn\n\n# Input\n\n"
        "<example_question>Bệnh gì?</example_question>\n<text>Keep {glossary} as it is.</text>\n"
    )
