#include "harness.hpp"

#include <exception>
#include <iostream>

int main() {
    int failed_tests = 0;
    for (const auto& [name, fn] : x15test::registry()) {
        const int before = x15test::failures();
        try {
            fn();
        } catch (const std::exception& ex) {
            ++x15test::failures();
            std::cerr << "EXCEPTION " << name << ": " << ex.what() << "\n";
        } catch (...) {
            ++x15test::failures();
            std::cerr << "EXCEPTION " << name << "\n";
        }
        if (x15test::failures() != before) {
            ++failed_tests;
            std::cout << "FAIL " << name << "\n";
        } else {
            std::cout << "ok   " << name << "\n";
        }
    }
    std::cout << x15test::passes() << " checks passed, " << x15test::failures()
              << " checks failed, " << failed_tests << " tests failed\n";
    return x15test::failures() == 0 ? 0 : 1;
}
