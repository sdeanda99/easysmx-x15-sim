#include "x15/json.hpp"

#include <charconv>
#include <cmath>
#include <system_error>

namespace x15 {
namespace {

class Parser {
public:
    explicit Parser(std::string_view text) : text_(text) {}

    JsonParse run() {
        JsonParse result;
        skip();
        if (!parseValue(result.value)) {
            result.ok = false;
            result.error = error_.empty() ? "invalid json" : error_;
            return result;
        }
        skip();
        if (i_ != text_.size()) {
            result.ok = false;
            result.error = "invalid json";
            return result;
        }
        result.ok = true;
        return result;
    }

private:
    bool fail(const char* message) {
        if (error_.empty()) {
            error_ = message;
        }
        return false;
    }

    void skip() {
        while (i_ < text_.size()) {
            const unsigned char c = static_cast<unsigned char>(text_[i_]);
            if (c != ' ' && c != '\t' && c != '\n' && c != '\r') {
                break;
            }
            ++i_;
        }
    }

    bool parseValue(Json& out) {
        if (i_ >= text_.size()) {
            return fail("invalid json");
        }
        const char c = text_[i_];
        if (c == '{') {
            return parseObject(out);
        }
        if (c == '[') {
            return parseArray(out);
        }
        if (c == '"') {
            out.type = Json::Type::String;
            return parseString(out.str);
        }
        if (c == 't' || c == 'f') {
            return parseBool(out);
        }
        if (c == 'n') {
            return parseNull(out);
        }
        if (c == '-' || (c >= '0' && c <= '9')) {
            return parseNumber(out);
        }
        return fail("invalid json");
    }

    bool parseObject(Json& out) {
        out.type = Json::Type::Object;
        ++i_;
        skip();
        if (i_ < text_.size() && text_[i_] == '}') {
            ++i_;
            return true;
        }
        while (i_ < text_.size()) {
            skip();
            if (i_ >= text_.size() || text_[i_] != '"') {
                return fail("invalid json");
            }
            std::string key;
            if (!parseString(key)) {
                return false;
            }
            skip();
            if (i_ >= text_.size() || text_[i_] != ':') {
                return fail("invalid json");
            }
            ++i_;
            skip();
            Json child;
            if (!parseValue(child)) {
                return false;
            }
            out.obj.insert_or_assign(std::move(key), std::move(child));
            skip();
            if (i_ >= text_.size()) {
                return fail("invalid json");
            }
            if (text_[i_] == ',') {
                ++i_;
                continue;
            }
            if (text_[i_] == '}') {
                ++i_;
                return true;
            }
            return fail("invalid json");
        }
        return fail("invalid json");
    }

    bool parseArray(Json& out) {
        out.type = Json::Type::Array;
        ++i_;
        skip();
        if (i_ < text_.size() && text_[i_] == ']') {
            ++i_;
            return true;
        }
        while (i_ < text_.size()) {
            Json child;
            if (!parseValue(child)) {
                return false;
            }
            out.arr.push_back(std::move(child));
            skip();
            if (i_ >= text_.size()) {
                return fail("invalid json");
            }
            if (text_[i_] == ',') {
                ++i_;
                skip();
                continue;
            }
            if (text_[i_] == ']') {
                ++i_;
                return true;
            }
            return fail("invalid json");
        }
        return fail("invalid json");
    }

    bool parseString(std::string& out) {
        if (i_ >= text_.size() || text_[i_] != '"') {
            return fail("invalid json");
        }
        ++i_;
        out.clear();
        while (i_ < text_.size()) {
            const unsigned char c = static_cast<unsigned char>(text_[i_]);
            ++i_;
            if (c == '"') {
                return true;
            }
            if (c == '\\') {
                if (i_ >= text_.size()) {
                    return fail("invalid json");
                }
                const char e = text_[i_];
                ++i_;
                switch (e) {
                case '"':
                case '\\':
                case '/':
                    out.push_back(e);
                    break;
                case 'b':
                    out.push_back('\b');
                    break;
                case 'f':
                    out.push_back('\f');
                    break;
                case 'n':
                    out.push_back('\n');
                    break;
                case 'r':
                    out.push_back('\r');
                    break;
                case 't':
                    out.push_back('\t');
                    break;
                case 'u':
                    if (!parseUnicode(out)) {
                        return false;
                    }
                    break;
                default:
                    return fail("invalid json");
                }
                continue;
            }
            if (c < 0x20) {
                return fail("invalid json");
            }
            out.push_back(static_cast<char>(c));
        }
        return fail("invalid json");
    }

    bool parseUnicode(std::string& out) {
        if (i_ + 4 > text_.size()) {
            return fail("invalid json");
        }
        unsigned code = 0;
        for (int n = 0; n < 4; ++n) {
            const char h = text_[i_++];
            code <<= 4U;
            if (h >= '0' && h <= '9') {
                code |= static_cast<unsigned>(h - '0');
            } else if (h >= 'a' && h <= 'f') {
                code |= static_cast<unsigned>(h - 'a' + 10);
            } else if (h >= 'A' && h <= 'F') {
                code |= static_cast<unsigned>(h - 'A' + 10);
            } else {
                return fail("invalid json");
            }
        }
        if (code >= 0xD800 && code <= 0xDFFF) {
            return fail("invalid json");
        }
        appendUtf8(out, code);
        return true;
    }

    static void appendUtf8(std::string& out, unsigned code) {
        if (code <= 0x7F) {
            out.push_back(static_cast<char>(code));
        } else if (code <= 0x7FF) {
            out.push_back(static_cast<char>(0xC0 | (code >> 6U)));
            out.push_back(static_cast<char>(0x80 | (code & 0x3FU)));
        } else {
            out.push_back(static_cast<char>(0xE0 | (code >> 12U)));
            out.push_back(static_cast<char>(0x80 | ((code >> 6U) & 0x3FU)));
            out.push_back(static_cast<char>(0x80 | (code & 0x3FU)));
        }
    }

    bool parseBool(Json& out) {
        out.type = Json::Type::Bool;
        if (text_.substr(i_, 4) == "true") {
            i_ += 4;
            out.b = true;
            return true;
        }
        if (text_.substr(i_, 5) == "false") {
            i_ += 5;
            out.b = false;
            return true;
        }
        return fail("invalid json");
    }

    bool parseNull(Json& out) {
        if (text_.substr(i_, 4) != "null") {
            return fail("invalid json");
        }
        i_ += 4;
        out.type = Json::Type::Null;
        return true;
    }

    bool parseNumber(Json& out) {
        const std::size_t start = i_;
        if (text_[i_] == '-') {
            ++i_;
        }
        if (i_ >= text_.size() || text_[i_] < '0' || text_[i_] > '9') {
            return fail("invalid json");
        }
        if (text_[i_] == '0') {
            ++i_;
        } else {
            while (i_ < text_.size() && text_[i_] >= '0' && text_[i_] <= '9') {
                ++i_;
            }
        }
        if (i_ < text_.size() && text_[i_] == '.') {
            ++i_;
            if (i_ >= text_.size() || text_[i_] < '0' || text_[i_] > '9') {
                return fail("invalid json");
            }
            while (i_ < text_.size() && text_[i_] >= '0' && text_[i_] <= '9') {
                ++i_;
            }
        }
        if (i_ < text_.size() && (text_[i_] == 'e' || text_[i_] == 'E')) {
            ++i_;
            if (i_ < text_.size() && (text_[i_] == '+' || text_[i_] == '-')) {
                ++i_;
            }
            if (i_ >= text_.size() || text_[i_] < '0' || text_[i_] > '9') {
                return fail("invalid json");
            }
            while (i_ < text_.size() && text_[i_] >= '0' && text_[i_] <= '9') {
                ++i_;
            }
        }
        double value = 0;
        const char* first = text_.data() + start;
        const char* last = text_.data() + i_;
        const auto parsed = std::from_chars(first, last, value);
        if (parsed.ec != std::errc() || parsed.ptr != last || !std::isfinite(value)) {
            return fail("invalid json");
        }
        out.type = Json::Type::Number;
        out.number = value;
        return true;
    }

    std::string_view text_;
    std::size_t i_ = 0;
    std::string error_;
};

}  // namespace

const Json* Json::find(std::string_view key) const {
    if (type != Type::Object) {
        return nullptr;
    }
    const auto it = obj.find(std::string(key));
    if (it == obj.end()) {
        return nullptr;
    }
    return &it->second;
}

JsonParse parseJson(std::string_view text) {
    Parser parser(text);
    return parser.run();
}

std::string jsonEscape(std::string_view text) {
    std::string out;
    out.reserve(text.size() + 8);
    for (const char ch : text) {
        const auto c = static_cast<unsigned char>(ch);
        switch (c) {
        case '"':
            out += "\\\"";
            break;
        case '\\':
            out += "\\\\";
            break;
        case '\b':
            out += "\\b";
            break;
        case '\f':
            out += "\\f";
            break;
        case '\n':
            out += "\\n";
            break;
        case '\r':
            out += "\\r";
            break;
        case '\t':
            out += "\\t";
            break;
        default:
            if (c < 0x20) {
                constexpr char hex[] = "0123456789abcdef";
                out += "\\u00";
                out.push_back(hex[c >> 4U]);
                out.push_back(hex[c & 0x0FU]);
            } else {
                out.push_back(static_cast<char>(c));
            }
            break;
        }
    }
    return out;
}

std::string formatNumber(double value) {
    if (!std::isfinite(value)) {
        value = 0;
    }
    const bool neg = value < 0;
    const double abs = std::fabs(value);
    const long long micro = std::llround(abs * 1000000.0);
    const long long whole = micro / 1000000;
    int frac = static_cast<int>(micro % 1000000);
    std::string out;
    if (neg && (whole != 0 || frac != 0)) {
        out.push_back('-');
    }
    out += std::to_string(whole);
    out.push_back('.');
    std::string digits = std::to_string(frac);
    while (digits.size() < 6) {
        digits.insert(digits.begin(), '0');
    }
    while (digits.size() > 1 && digits.back() == '0') {
        digits.pop_back();
    }
    out += digits;
    return out;
}

}  // namespace x15
