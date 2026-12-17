#pragma once

#include <cstdlib>
#include <iostream>
#include <string>
#include <utility>
#include <vector>

namespace x15test {

inline std::vector<std::pair<const char*, void (*)()>>& registry() {
    static std::vector<std::pair<const char*, void (*)()>> tests;
    return tests;
}

inline int& failures() {
    static int count = 0;
    return count;
}

inline int& passes() {
    static int count = 0;
    return count;
}

struct Registrar {
    Registrar(const char* name, void (*fn)()) { registry().emplace_back(name, fn); }
};

template <typename A, typename B>
void expectEq(const A& left, const B& right, const char* left_text, const char* right_text,
              const char* file, int line) {
    if (left == right) {
        ++passes();
        return;
    }
    ++failures();
    std::cerr << "FAIL " << file << ":" << line << " " << left_text << " == " << right_text << "\n"
              << "  left:  " << left << "\n"
              << "  right: " << right << "\n";
}

inline void expectTrue(bool value, const char* text, const char* file, int line) {
    if (value) {
        ++passes();
        return;
    }
    ++failures();
    std::cerr << "FAIL " << file << ":" << line << " " << text << "\n";
}

}  // namespace x15test

#define TEST(fn)                                                          \
    static void fn();                                                     \
    static const ::x15test::Registrar fn##_registrar(#fn, &fn);           \
    static void fn()

#define EXPECT(cond) ::x15test::expectTrue(static_cast<bool>(cond), #cond, __FILE__, __LINE__)
#define EXPECT_EQ(a, b) ::x15test::expectEq((a), (b), #a, #b, __FILE__, __LINE__)
