#include "harness.hpp"

#include "x15/json.hpp"

TEST(json_parses_compact_object) {
    const auto parsed = x15::parseJson(R"({"cmd":"set","buttons":{"a":1},"axes":{"lx":-0.5}})");
    EXPECT(parsed.ok);
    EXPECT(parsed.value.isObject());
    const x15::Json* cmd = parsed.value.find("cmd");
    EXPECT(cmd != nullptr && cmd->isString());
    EXPECT_EQ(cmd->str, std::string("set"));
    const x15::Json* buttons = parsed.value.find("buttons");
    EXPECT(buttons != nullptr && buttons->isObject());
    EXPECT_EQ(buttons->find("a")->number, 1.0);
    EXPECT_EQ(parsed.value.find("axes")->find("lx")->number, -0.5);
}

TEST(json_rejects_truncated_and_trailing) {
    EXPECT(!x15::parseJson("{").ok);
    EXPECT(!x15::parseJson("").ok);
    EXPECT(!x15::parseJson("{\"a\":1} trailing").ok);
    EXPECT(!x15::parseJson("[1,2,]").ok);
    EXPECT(x15::parseJson("[1, true, null, \"z\"]").ok);
}

TEST(json_string_escapes_and_unicode) {
    const auto parsed = x15::parseJson(R"("a\"b\u0041")");
    EXPECT(parsed.ok);
    EXPECT_EQ(parsed.value.str, std::string("a\"bA"));
    EXPECT_EQ(x15::jsonEscape("a\"b\n"), std::string("a\\\"b\\n"));
}

TEST(json_formats_axes_without_locale_noise) {
    EXPECT_EQ(x15::formatNumber(0), std::string("0.0"));
    EXPECT_EQ(x15::formatNumber(0.5), std::string("0.5"));
    EXPECT_EQ(x15::formatNumber(-1), std::string("-1.0"));
    EXPECT_EQ(x15::formatNumber(1), std::string("1.0"));
    EXPECT_EQ(x15::formatNumber(0.25), std::string("0.25"));
    EXPECT_EQ(x15::formatNumber(-0.0), std::string("0.0"));
}
