import unittest

from app.domain.prompts import build_prompt_bundle


class PromptReactionTests(unittest.TestCase):
    def test_example_channels(self):
        settings = {"persona_profile":{"conversation_examples":[{"user":"hola","assistant":"saludo único"}]}}
        prompts = build_prompt_bundle(settings, "hola")
        for key, value in prompts.items():
            self.assertEqual("saludo único" in value, key in ("vtuber", "vtuber_shandrew"))
        self.assertNotIn("saludo único", build_prompt_bundle(settings)["vtuber"])

    def test_cloud_example_limit(self):
        from app.domain.prompts import example_block
        examples = [{"user":"hola", "assistant":str(i)} for i in range(12)]
        self.assertEqual(example_block(examples, "hola").count('"assistant"'), 10)

    def test_rank_examples(self):
        from app.domain.prompts import example_block
        pairs = [{"user": q, "assistant": a} for q,a in [
            ("música","segunda"), ("musica favorita","primera"), ("comida","otra"), ("musica"," ")]]
        block = example_block(pairs, "¿Tu música favorita?")
        self.assertLess(block.index("primera"), block.index("segunda"))
        self.assertNotIn("otra", block)
        self.assertEqual("", example_block(pairs, "adiós"))

    def test_active_rules(self):
        rules = ["clásica", {"text":"oculta", "enabled":False}, {"text":"visible", "enabled":True}]
        prompt = build_prompt_bundle({"persona_profile":{"rules":rules}})["vtuber"]
        self.assertIn("clásica", prompt)
        self.assertIn("visible", prompt)
        self.assertNotIn("oculta", prompt)

    def test_voice_and_chat_share_traits_across_providers(self):
        for provider in ("local", "openrouter", "gemini"):
            with self.subTest(provider=provider):
                prompts = build_prompt_bundle({
                    "ai_provider": provider,
                    "persona_profile": {"trait_levels": {"humor": 87, "initiative": 5}},
                })
                for channel in ("vtuber", "vtuber_shandrew"):
                    self.assertIn("Humor (87/100): Bromea con frecuencia", prompts[channel])
                    self.assertIn("Iniciativa (5/100): Limítate a responder", prompts[channel])
                self.assertNotIn("Humor (87/100)", prompts["assist"])
                self.assertNotIn("Humor (87/100)", prompts["mod"])

    def test_trait_levels_are_explicit_and_bounded(self):
        def prompt(levels):
            return build_prompt_bundle({"persona_profile": {"trait_levels": levels}})["vtuber"]

        self.assertEqual(build_prompt_bundle({})["vtuber"], prompt({}))
        self.assertEqual(prompt({}), prompt({"energy": 101, "humor": True, "kindness": "alto"}))
        for key in ("sarcasm", "kindness", "energy", "humor", "formality", "initiative"):
            with self.subTest(key=key):
                variants = [prompt({key: level}) for level in (0, 50, 100)]
                self.assertEqual(len(set(variants)), 3)
                self.assertNotIn(prompt({}), variants)
        self.assertIn("sin ironía", prompt({"sarcasm": 0}))
        self.assertIn("registro formal", prompt({"formality": 100}))

    def test_updated_personality_reaches_voice_and_chat(self):
        settings = {"persona_profile": {
            "name": "Aurora",
            "speech_style": {"tone": "Formal", "modismos": ["De una"]},
            "relationships": {"Alex": "Hermano"},
            "rules": ["Habla en español"],
        }}
        original = build_prompt_bundle(settings)
        settings["persona_profile"]["speech_style"]["tone"] = "Cercano"
        updated = build_prompt_bundle(settings)
        for key in ("vtuber", "vtuber_shandrew"):
            with self.subTest(key=key):
                self.assertIn("tone: Formal", original[key])
                self.assertNotIn("tone: Formal", updated[key])
                for value in ("Aurora", "tone: Cercano", "De una", "Alex: Hermano", "Habla en español"):
                    self.assertIn(value, updated[key])

    def test_primary_vtuber_prompt_requests_supported_emotion_or_none(self):
        prompt = build_prompt_bundle({})["vtuber_shandrew"]

        self.assertIn("[[REACTION:none]]", prompt)
        self.assertIn("happy, sad, angry, surprised, excited, sleepy, thinking, confused, shy", prompt)
        self.assertIn("[[REACTION:none]] es la opción habitual", prompt)
        self.assertIn("No añadas una emoción por defecto", prompt)

    def test_chat_vtuber_prompt_requests_supported_emotion_or_none(self):
        prompt = build_prompt_bundle({})["vtuber"]

        self.assertIn("[[REACTION:none]]", prompt)
        self.assertIn("happy, sad, angry, surprised, excited, sleepy, thinking, confused, shy", prompt)
        self.assertIn("[[REACTION:none]] es la opción habitual", prompt)
        self.assertIn("No añadas una emoción por defecto", prompt)


if __name__ == "__main__":
    unittest.main()
