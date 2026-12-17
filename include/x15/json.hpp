#pragma once

#include <map>
#include <string>
#include <string_view>
#include <vector>

namespace x15 {

struct Json {
    enum class Type { Null, Bool, Number, String, Array, Object };

    Type type = Type::Null;
    bool b = false;
    double number = 0;
    std::string str;
    std::vector<Json> arr;
    std::map<std::string, Json> obj;

    bool isNull() const { return type == Type::Null; }
    bool isBool() const { return type == Type::Bool; }
    bool isNumber() const { return type == Type::Number; }
    bool isString() const { return type == Type::String; }
    bool isArray() const { return type == Type::Array; }
    bool isObject() const { return type == Type::Object; }

    const Json* find(std::string_view key) const;
};

struct JsonParse {
    bool ok = false;
    Json value;
    std::string error;
};

JsonParse parseJson(std::string_view text);
std::string jsonEscape(std::string_view text);
std::string formatNumber(double value);

}  // namespace x15
