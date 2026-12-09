#end to end tests: each one writes a few headers into a scratch project, runs pycppgen on it the way a build
#does, and checks what it generated. needs the libclang bindings; the HLSL tests also need dxc and
#spirv-cross (VULKAN_SDK, or PYCPPGEN_DXC and PYCPPGEN_SPIRV_CROSS) and are skipped without them.
#
#   python -m unittest discover -s tests -v
#
#PYCPPGEN_SRC points the tests at another copy of src/ (to compare against an older pycppgen, say).
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

SRC = os.environ.get("PYCPPGEN_SRC", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
SCRIPT = os.path.abspath(os.path.join(SRC, "pycppgen.py"))

sys.path.insert(0, os.path.abspath(SRC))
from pyhlslgen import FindShaderTool

HAVE_SHADER_TOOLS = FindShaderTool("PYCPPGEN_DXC", "dxc") is not None and FindShaderTool("PYCPPGEN_SPIRV_CROSS", "spirv-cross") is not None
HAVE_SLANG = FindShaderTool("PYCPPGEN_SLANGC", "slangc") is not None

class Project :
    #<root>/source/<name> is the project, so the .gen.hlsli land in <root>/shaders/Types as they do in a real tree
    def __init__(self, root : str, name : str = "proj") :
        self.root = root
        self.path = os.path.join(root, "source", name)
        os.makedirs(self.path, exist_ok=True)

    def write(self, relPath : str, text : str) :
        path = os.path.join(self.path, relPath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f :
            f.write(textwrap.dedent(text))
        return path

    def remove(self, relPath : str) :
        os.remove(os.path.join(self.path, relPath))

    def read(self, relPath : str) -> str :
        with open(os.path.join(self.path, relPath), encoding="utf-8") as f :
            return f.read()

    def exists(self, relPath : str) -> bool :
        return os.path.exists(os.path.join(self.path, relPath))

    def hlsli(self, name : str) -> str :
        return os.path.join(self.root, "shaders", "Types", name)

    def run(self, *extra, check : bool = True, script : str = SCRIPT, env : dict = None) -> subprocess.CompletedProcess :
        #a separate process per run, as a build does: pycppgen keeps its state in module globals
        runEnv = None if env is None else { **os.environ, **env }
        result = subprocess.run([sys.executable, script, self.path, *extra], capture_output=True, text=True, cwd=self.root, env=runEnv)
        if check and result.returncode != 0 :
            raise AssertionError(f"pycppgen failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
        return result

#errors libclang finds in a C++ file: a compile check of generated code, with template instantiation, and
#no compiler needed beyond the libclang the generator already uses
def CompileErrors(path : str, includeDirs : list) -> list :
    import clang.cindex
    #-Wno-invalid-constexpr: the generated offset() is offsetof in a constexpr function, which Clang
    #refuses as a constant expression (MSVC and GCC, the compilers the engine is built with, accept it)
    args = ["-x", "c++", "-std=c++20", "-fsyntax-only", "-Wno-invalid-constexpr"] + [f"-I{d}" for d in includeDirs]
    tu = clang.cindex.Index.create().parse(path, args=args)
    #only errors in the scratch project count: a libclang older than the installed standard library
    #reports a few errors inside it (MSVC's STL asks for a newer Clang), which say nothing about our code
    root = os.path.dirname(os.path.dirname(includeDirs[0]))
    def ours(d) :
        return d.location.file is not None and os.path.abspath(d.location.file.name).startswith(os.path.abspath(root))
    return [str(d) for d in tu.diagnostics if d.severity >= clang.cindex.Diagnostic.Error and ours(d)]

class TestCase(unittest.TestCase) :
    #assertIn would print the whole generated file on a failure
    def assertHas(self, needle : str, text : str) :
        if needle not in text : self.fail(f"missing: {needle!r}")

    def assertHasNot(self, needle : str, text : str) :
        if needle in text : self.fail(f"unexpected: {needle!r}")

    def setUp(self) :
        self.tmp = tempfile.mkdtemp(prefix="pycppgen_test_")
        self.project = Project(self.tmp)

    def tearDown(self) :
        shutil.rmtree(self.tmp, ignore_errors=True)

class TestExclude(TestCase) :
    def test_exclude_leaves_the_declaration_out(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SKept
            {
                //$[[pycppgen serialize]]
                int A;
                //$[[pycppgen serialize;exclude]]
                int B;
            };

            //$[[pycppgen exclude]]
            struct SDropped { int C; };

            //$[[pycppgen exclude=false]]
            struct SNotDropped { int D; };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHas("struct pycppgen<SKept>", gen)
        self.assertHas("get_A_member_variable_info", gen)
        self.assertHasNot("get_B_member_variable_info", gen)
        self.assertHasNot("SDropped", gen)
        self.assertHas("struct pycppgen<SNotDropped>", gen)

class TestCommentPlacement(TestCase) :
    def test_a_trailing_tag_does_not_tag_the_next_member(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct S
            {
                int A; //$[[pycppgen serialize]]
                int B;
                //$[[pycppgen serialize]]
                int C; // a plain comment
                int D;
            };
            //$[[pycppgen]]
            enum class E { X, //$[[pycppgen hidden]]
                Y };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHasNot("get_B_member_variable_info", gen)
        self.assertHasNot("get_D_member_variable_info", gen)
        self.assertHas("get_C_member_variable_info", gen)
        self.assertHas('if (value == E::X) {\n\t\t\treturn {\n\t\t\t\t{ "hidden", "" }', gen)

class TestPycppgenInclude(TestCase) :
    def test_an_included_type_is_reflected_without_a_tag(self) :
        self.project.write("a.h", """
            //$[[pycppgen-include ns::SPlain]]
            namespace ns { struct SPlain { int A; }; struct SOther { int B; }; }
            //$[[pycppgen]]
            struct STagged { int C; };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHas("struct pycppgen<ns::SPlain>", gen)
        self.assertHasNot("SOther", gen)

class TestMachineHooks(TestCase) :
    #vkfw's networking plan (step 4e-6, section F): a struct carrying a `net_machine` member declares that
    #machine's hooks as untagged methods named Enter<M>_<S>, Leave<M>_<S>, Tick<M>_<S> and Look<M>. They are
    #included without an annotation; every other untagged method stays out, as before.
    def test_machine_hooks_are_reflected_without_an_annotation(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SNetStateMachine { int Current; };
            //$[[pycppgen]]
            struct SCrate
            {
                //$[[pycppgen net_machine;initial=Whole;to=Whole:Cracked|Rubble,Cracked:Rubble]]
                SNetStateMachine Life;
                void EnterLife_Rubble(int from) {}
                void LeaveLife_Whole(int to) {}
                void TickLife_Cracked(float dt) {}
                void LookLife(int state, float since) {}
                void Unrelated() {}
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        for name in ("EnterLife_Rubble", "LeaveLife_Whole", "TickLife_Cracked", "LookLife") :
            self.assertHas(f'std::string_view("{name}")', gen)
        self.assertHasNot('std::string_view("Unrelated")', gen)
        #the machine annotation itself reaches the member's info verbatim -- vkfw's registration reads it there
        self.assertHas('{ "net_machine", "" }', gen)
        self.assertHas('{ "initial", "Whole" }', gen)
        self.assertHas('{ "to", "Whole:Cracked|Rubble,Cracked:Rubble" }', gen)

    def test_hook_shapes_need_a_machine_member_to_be_included(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SCrate
            {
                int Health;
                void EnterLife_Rubble(int from) {}
                void LookLife(int state) {}
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHasNot('std::string_view("EnterLife_Rubble")', gen)
        self.assertHasNot('std::string_view("LookLife")', gen)

    def test_near_miss_names_are_not_hooks(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SNetStateMachine { int Current; };
            //$[[pycppgen]]
            struct SCrate
            {
                //$[[pycppgen net_machine;initial=Whole]]
                SNetStateMachine Life;
                void EnterLife(int from) {}
                void LookAtTarget() {}
                void EnterDoor_Open(int from) {}
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHasNot('std::string_view("EnterLife")', gen)
        self.assertHasNot('std::string_view("LookAtTarget")', gen)
        self.assertHasNot('std::string_view("EnterDoor_Open")', gen)

    def test_net_machine_false_is_not_a_machine(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SNetStateMachine { int Current; };
            //$[[pycppgen]]
            struct SCrate
            {
                //$[[pycppgen net_machine=false]]
                SNetStateMachine Life;
                void LookLife(int state) {}
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHasNot('std::string_view("LookLife")', gen)

class TestAttributeGrammar(unittest.TestCase) :
    def split(self, text) :
        from pycppgen import SplitAttributes
        return SplitAttributes(text)

    def test_unquoted_values_parse_as_before(self) :
        self.assertEqual(self.split("serialize;editable;category=Transform;step=0.1f"),
                         [("serialize", ""), ("editable", ""), ("category", "Transform"), ("step", "0.1f")])
        self.assertEqual(self.split(" a = b c ; d ;"), [("a", "b c"), ("d", "")])
        self.assertEqual(self.split("requires=Other:Value;options=a|b|c"), [("requires", "Other:Value"), ("options", "a|b|c")])

    def test_quoted_value_keeps_semicolons_and_equals(self) :
        self.assertEqual(self.split('tooltip="0 is off; 1 is on, a=b";label=X'), [("tooltip", "0 is off; 1 is on, a=b"), ("label", "X")])
        self.assertEqual(self.split('tooltip = "say \\"hi\\" \\\\ bye" ;x'), [("tooltip", 'say "hi" \\ bye'), ("x", "")])

    def test_second_equals_is_part_of_the_value(self) :
        self.assertEqual(self.split("expr=a=b"), [("expr", "a=b")])

    def test_empty_attributes_are_skipped(self) :
        self.assertEqual(self.split(";;a;; ;"), [("a", "")])

class TestAttributes(TestCase) :
    def test_quoted_tooltip_reaches_the_generated_code_whole(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SConfig
            {
                //$[[pycppgen tooltip="0 is off; higher is \\"more\\"";clamp_min=0]]
                int Level;
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHas('{ "tooltip", "0 is off; higher is \\"more\\"" }', gen)
        self.assertHas('{ "clamp_min", "0" }', gen)

    #214: the registration binds these from the pointer, not by searching the type's functions by name; the search stays generated
    def test_a_function_attribute_gives_the_member_info_a_pointer_to_the_function(self) :
        self.project.write("a.h", """
            #pragma once
            //$[[pycppgen]]
            struct SThing
            {
                //$[[pycppgen editable;read_only=IsLocked;hidden_if=IsHidden;on_edit=OnLevelChanged]]
                int Level;
            protected:
                //$[[pycppgen]]
                bool IsLocked() const { return false; }
                //$[[pycppgen]]
                bool IsHidden() const { return false; }
                //$[[pycppgen]]
                void OnLevelChanged() {}
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHas("static constexpr auto read_only_function() { return &Level_info::IsLocked; }", gen)
        self.assertHas("static constexpr auto hidden_if_function() { return &Level_info::IsHidden; }", gen)
        self.assertHas("static constexpr auto on_edit_function() { return &Level_info::OnLevelChanged; }", gen)
        self.assertHas("static bool find_function_by_name(", gen)
        #the pointers have the functions' own types, protected as they are
        path = self.project.write("check.cpp", """
            #include "pycppgen.gen.h"
            using info_t = decltype(pycppgen<SThing>::get_Level_member_variable_info());
            bool (SThing::* readOnly)() const = info_t::read_only_function();
            bool (SThing::* hidden)() const = info_t::hidden_if_function();
            void (SThing::* changed)() = info_t::on_edit_function();
            """)
        self.assertEqual(CompileErrors(path, [self.project.path]), [])

    def test_a_function_attribute_on_a_using_declaration_fails_the_run(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SBase {
                //$[[pycppgen editable]]
                int Scale;
                //$[[pycppgen]]
                void OnScaleChanged() {}
            };
            //$[[pycppgen]]
            struct SDerived : SBase {
                //$[[pycppgen on_edit=OnScaleChanged]]
                using SBase::Scale;
            };
            """)
        result = self.project.run(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertHas("on_edit= on `using ...::Scale;` is not supported", result.stdout + result.stderr)

    def test_the_old_on_change_attribute_fails_the_run_naming_on_edit(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SThing
            {
                //$[[pycppgen editable;on_change=OnLevelChanged]]
                int Level;
                //$[[pycppgen]]
                void OnLevelChanged() {}
            };
            """)
        result = self.project.run(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertHas("SThing::Level: on_change= was renamed to on_edit=", result.stdout + result.stderr)

    def test_a_function_attribute_that_is_not_a_name_fails_the_run(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SThing
            {
                //$[[pycppgen read_only=Is Locked]]
                int Level;
            };
            """)
        result = self.project.run(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertHas("read_only='Is Locked' must name a member function of the type", result.stdout + result.stderr)

    def test_a_using_declaration_overrides_attributes_without_the_include_flag(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SBase {
                //$[[pycppgen editable]]
                int Scale;
            };
            //$[[pycppgen]]
            struct SDerived : SBase {
                //$[[pycppgen visible=false]]
                using SBase::Scale;
            };
            """)
        self.project.run()
        gen = self.project.read("a.gen.h")
        self.assertHas('result["visible"] = "false";', gen)
        self.assertHasNot('result["include"]', gen)

    def test_non_ascii_text_is_read_and_written_as_utf8(self) :
        #Ł is C5 81 in UTF-8, and 0x81 is not a cp1252 character: decoding it in the locale's encoding failed
        self.project.write("a.h", """
            //Łódź
            //$[[pycppgen]]
            struct SUnits
            {
                //$[[pycppgen tooltip=in °C → shown in °F]]
                float Temperature;
            };
            """)
        self.project.run()
        with open(os.path.join(self.project.path, "a.gen.h"), "rb") as f :
            gen = f.read()
        self.assertIn("in °C → shown in °F".encode("utf-8"), gen)

class TestHlslEnum(TestCase) :
    def test_flags_and_bitmask_set_is_bitmask(self) :
        self.project.write("Enums.h", """
            //$[[pycppgen hlsl;flags]]
            enum class EFlags : unsigned int { A = 1, B = 2 };
            //$[[pycppgen hlsl;bitmask]]
            enum class EBitmask : unsigned int { A = 1, B = 2 };
            //$[[pycppgen hlsl]]
            enum class EPlain : unsigned int { A = 0, B = 1 };
            //$[[pycppgen hlsl]]
            enum class ESigned : int { Neg = -1, Zero = 0 };
            //$[[pycppgen hlsl]]
            enum class EShort : short { Neg = -2 };
            //$[[pycppgen hlsl]]
            enum class EUnsignedShort : unsigned short { A = 2 };
            """)
        self.project.run()
        with open(self.project.hlsli("Enums.gen.hlsli"), encoding="utf-8") as f :
            hlsl = f.read()
        def block(name) :
            return hlsl[hlsl.index(f"struct pyhlslgen<{name}>") :][:400]
        self.assertHas("is_bitmask   = true", block("EFlags"))
        self.assertHas("is_bitmask   = true", block("EBitmask"))
        self.assertHas("is_bitmask   = false", block("EPlain"))
        self.assertHas("static const int ESigned_Neg = -1;", hlsl)
        self.assertHas("static const int EShort_Neg = -2;", hlsl)
        self.assertHas("static const uint EUnsignedShort_A = 2;", hlsl)

class TestCache(TestCase) :
    def test_a_change_to_any_script_regenerates_everything(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct SA { int A; };
            """)
        scripts = os.path.join(self.tmp, "src")
        shutil.copytree(SRC, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        script = os.path.join(scripts, "pycppgen.py")
        self.project.run(script=script)
        self.assertNotIn("Outdated file cache", self.project.run(script=script).stdout)
        for name in ("pyhlslgen.py", "common.py") :
            future = os.path.getmtime(self.project.path + "/pycppgen.cache") + 10
            os.utime(os.path.join(scripts, name), (future, future))
            self.assertIn("Outdated file cache", self.project.run(script=script).stdout, name)
            os.utime(os.path.join(scripts, name), (0, 0))

class TestParents(TestCase) :
    def test_a_reflected_global_base_from_another_header_is_a_parent(self) :
        self.project.write("Base.h", """
            #pragma once
            //$[[pycppgen]]
            struct SBase { virtual ~SBase() = default; int A; };
            struct SUnreflected { int C; };
            """)
        self.project.write("Derived.h", """
            #pragma once
            #include "Base.h"
            //$[[pycppgen]]
            struct SDerived : SBase, SUnreflected { int B; };
            """)
        self.project.run()
        gen = self.project.read("Derived.gen.h")
        self.assertHas("struct pycppgen<SDerived> : SDerived, virtual pycppgen<SBase>{", gen)

class TestIncremental(TestCase) :
    def touch_after_cache(self, relPath : str) :
        future = os.path.getmtime(os.path.join(self.project.path, "pycppgen.cache")) + 10
        os.utime(os.path.join(self.project.path, relPath), (future, future))

    def test_a_changed_include_reparses_the_header(self) :
        self.project.write("Base.h", """
            #pragma once
            namespace ns {
            //$[[pycppgen]]
            struct SBase { virtual ~SBase() = default; int A; };
            }
            """)
        self.project.write("Derived.h", """
            #pragma once
            #include "Base.h"
            namespace ns {
            //$[[pycppgen]]
            struct SDerived : SBase { int B; };
            }
            """)
        self.project.run()
        gen = self.project.read("Derived.gen.h")
        self.assertHas("virtual pycppgen<ns::SBase>", gen)

        #the base loses its tag; Derived.h itself does not change
        self.project.write("Base.h", """
            #pragma once
            namespace ns {
            //$[[pycppgen-include SOther]]
            struct SBase { virtual ~SBase() = default; int A; };
            }
            """)
        self.touch_after_cache("Base.h")
        self.project.run()
        self.assertHasNot("pycppgen<ns::SBase>", self.project.read("Derived.gen.h"))
        self.assertHasNot("ns::SBase", self.project.read("pycppgen.gen.h"))

class TestHlslOutputs(TestCase) :
    #an `hlsl` enum is enough to give a header a .gen.hlsli, and needs no shader compiler
    HLSL_ENUM = """
        #pragma once
        //$[[pycppgen hlsl]]
        enum class E{0} : unsigned int {{ A = 0 }};
        """

    def test_a_fresh_tree_with_many_hlsl_headers(self) :
        #the workers used to race to create shaders/Types, and the losers failed
        for i in range(16) :
            self.project.write(f"H{i}.h", self.HLSL_ENUM.format(f"H{i}"))
        self.project.run()
        for i in range(16) :
            self.assertTrue(os.path.exists(self.project.hlsli(f"H{i}.gen.hlsli")))

    def test_a_renamed_header_takes_its_hlsli_along(self) :
        self.project.write("Old.h", self.HLSL_ENUM.format("Old"))
        self.project.run()
        self.assertTrue(os.path.exists(self.project.hlsli("Old.gen.hlsli")))

        self.project.remove("Old.h")
        self.project.write("New.h", self.HLSL_ENUM.format("New"))
        self.project.run()
        self.assertFalse(os.path.exists(self.project.hlsli("Old.gen.hlsli")))
        self.assertTrue(os.path.exists(self.project.hlsli("New.gen.hlsli")))

    def test_a_header_that_loses_its_hlsl_loses_its_hlsli(self) :
        self.project.write("A.h", self.HLSL_ENUM.format("A"))
        self.project.run()
        self.project.write("A.h", """
            //$[[pycppgen]]
            enum class EA : unsigned int { A = 0 };
            """)
        self.project.run()
        self.assertFalse(os.path.exists(self.project.hlsli("A.gen.hlsli")))

    def test_two_headers_writing_the_same_hlsli_fail_the_run(self) :
        self.project.write("a/Same.h", self.HLSL_ENUM.format("One"))
        self.project.write("b/Same.h", self.HLSL_ENUM.format("Two"))
        result = self.project.run(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Same.gen.hlsli", result.stdout)

    def test_a_namesake_without_hlsl_leaves_the_hlsli_alone(self) :
        self.project.write("a/Same.h", self.HLSL_ENUM.format("One"))
        self.project.write("b/Same.h", """
            //uses a _pyhlslgen struct from elsewhere
            //$[[pycppgen]]
            struct SUser { int A; };
            """)
        for _ in range(2) :
            self.project.run()
            self.assertTrue(os.path.exists(self.project.hlsli("Same.gen.hlsli")))

    def test_a_dependency_writing_the_same_hlsli_fails_the_run(self) :
        lib = Project(self.tmp, "lib")
        lib.write("Same.h", self.HLSL_ENUM.format("One"))
        lib.run()
        self.project.write("Same.h", self.HLSL_ENUM.format("Two"))
        result = self.project.run("--P../lib", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Same.gen.hlsli", result.stdout)

#the structs every layout test of the Slang path lays out: each layout, a nested struct, arrays of scalars, vectors, structs and
#matrices, and the case that made the option (a uint4 array straight after a scalar, at a 4-byte offset in a relaxed buffer)
kLayoutMix = """
    using int64_t = long long;
    struct SInner_pyhlslgen { float3 A; uint B; };
    struct SRelaxed_pyhlslgen
    {
        uint4 Data;
        float3 Color;
        float Opacity;
        uint X;
        uint4 Records[8];
        float4x4 M;
        SInner_pyhlslgen Inner[2];
        float2 Uv;
        float16_t3 Half;
        uint Y;
        SInner_pyhlslgen After[2];
    };
    struct SUniformInner_pyhlslgen_uniform { float4 A; };
    struct SUniform_pyhlslgen_uniform { SUniformInner_pyhlslgen_uniform Inner; float3 B; float C; float4 D[3]; float4x4 M; };
    struct SScalar_pyhlslgen_scalar { int64_t A; uint B; float3 C; float D[3]; };
    """

@unittest.skipUnless(HAVE_SHADER_TOOLS and HAVE_SLANG, "needs dxc, spirv-cross and slangc")
class TestHlslLayoutSlang(TestCase) :
    def generate(self, env : dict, check : bool = True) :
        self.project.write("Mix.h", kLayoutMix)
        result = self.project.run(check=check, env=env)
        path = self.project.hlsli("Mix.gen.hlsli")
        if not os.path.exists(path) :
            return result, ""
        with open(path, encoding="utf-8") as f :
            return result, f.read()

    def struct(self, hlsl : str, name : str) -> str :
        start = hlsl.index(f"struct {name}\n")
        return hlsl[start : hlsl.index("};", start)]

    def test_dxc_and_slang_agree_on_every_layout(self) :
        #both: each compiler lays every struct out, and a difference fails the run naming the member
        result, hlsl = self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "both" })
        self.assertHas("uint4 Records[8];", self.struct(hlsl, "SRelaxed"))

    def test_slang_alone_generates_what_dxc_does(self) :
        _, byDxc = self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "dxc" })
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.project = Project(self.tmp)
        _, bySlang = self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "slang" })
        for name in ("SRelaxed", "SUniform", "SScalar") :
            #the offsets and sizes, which are what the C++ side must match; the type spellings are the same HLSL names
            self.assertEqual(self.struct(byDxc, name), self.struct(bySlang, name), name)

    def test_a_vector_array_is_aligned_to_16_bytes_on_request(self) :
        _, plain = self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "slang" })
        self.assertHas("// Offset: 36 - Size: 128", self.struct(plain, "SRelaxed"))
        _, aligned = self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "slang", "PYCPPGEN_ALIGN_VECTOR_ARRAYS" : "1" })
        relaxed = self.struct(aligned, "SRelaxed")
        self.assertHas("// Offset: 48 - Size: 128", relaxed)
        #the gap is padding the C++ struct declares too, and nothing after the array moved relative to it
        self.assertHas("_pad0_SRelaxed;", relaxed)

    def test_a_change_of_layout_settings_lays_everything_out_again(self) :
        self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "slang" })
        result, aligned = self.generate({ "PYCPPGEN_LAYOUT_COMPILER" : "slang", "PYCPPGEN_ALIGN_VECTOR_ARRAYS" : "1" })
        self.assertIn("HLSL layout settings changed", result.stdout)
        self.assertHas("// Offset: 48 - Size: 128", self.struct(aligned, "SRelaxed"))

@unittest.skipUnless(HAVE_SHADER_TOOLS, "needs dxc and spirv-cross")
class TestHlslLayout(TestCase) :
    def generate(self, header : str, text : str, check : bool = True) :
        self.project.write(header, text)
        result = self.project.run(check=check)
        path = self.project.hlsli(header.replace(".h", ".gen.hlsli"))
        hlsl = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        return result, hlsl

    def struct(self, hlsl : str, name : str) -> str :
        start = hlsl.index(f"struct {name}\n")
        return hlsl[start : hlsl.index("};", start)]

    def test_a_nested_struct_named_like_its_owner_is_not_taken_for_it(self) :
        _, hlsl = self.generate("Light.h", """
            struct SLightData_pyhlslgen { float3 A; float B; };
            struct SLight_pyhlslgen
            {
                SLightData_pyhlslgen D;
                float C[4];
                float2 E;
            };
            """)
        light = self.struct(hlsl, "SLight")
        self.assertHas("SLightData D;", light)
        self.assertHas("float C[4];", light)
        self.assertHasNot("float3 A;", light)

    def test_int64_is_eight_bytes(self) :
        _, hlsl = self.generate("Wide.h", """
            using int64_t = long long;
            struct SWide_pyhlslgen_scalar { int64_t A; uint B; };
            """)
        wide = self.struct(hlsl, "SWide")
        self.assertHas("// Offset: 0 - Size: 8", wide)
        self.assertHas("// Offset: 8 - Size: 4", wide)

    def test_a_uniform_double_array_is_laid_out(self) :
        _, hlsl = self.generate("Doubles.h", """
            struct SDoubles_pyhlslgen_uniform { double2 D[2]; float F; };
            """)
        doubles = self.struct(hlsl, "SDoubles")
        #a 16-byte element: double2 as declared. (1 + 2) / 2 * 2 made it double3, 32 bytes on the GPU, 24 in C++
        self.assertHas("double2 D[2];", doubles)
        self.assertHas("// Offset: 0 - Size: 32", doubles)

    def test_a_uniform_struct_starting_with_a_nested_struct(self) :
        _, hlsl = self.generate("Nested.h", """
            struct SInner_pyhlslgen_uniform { float4 A; };
            struct SOuter_pyhlslgen_uniform { SInner_pyhlslgen_uniform Inner; float4 B; };
            """)
        self.assertHas("SInner Inner;", self.struct(hlsl, "SOuter"))

    def test_an_array_whose_gpu_stride_cpp_cannot_match_fails_the_run(self) :
        #a 12-byte uniform struct: 16-byte array elements in a constant buffer, 12 in C++
        result, _ = self.generate("Stride.h", """
            struct SInner_pyhlslgen_uniform { float3 A; };
            struct SOuter_pyhlslgen_uniform { SInner_pyhlslgen_uniform Inner[2]; float4 B; };
            """, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("array stride of 16", result.stdout)

    def test_an_unsupported_member_fails_the_run(self) :
        result, _ = self.generate("Bad.h", """
            struct SBad_pyhlslgen { float A; bool B; };
            """, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported type", result.stdout)

    def test_structs_of_the_same_name_in_two_headers(self) :
        #laid out in parallel, each in its own scratch folder: they shared tmp__SPush.tmp_hlsl
        for i in range(8) :
            fields = "".join(f"float F{j}; " for j in range(i + 1))
            self.project.write(f"P{i}.h", f"namespace n{i} {{ struct SPush_pyhlslgen {{ {fields}}}; }}\n")
        self.project.run()
        for i in range(8) :
            with open(self.project.hlsli(f"P{i}.gen.hlsli"), encoding="utf-8") as f :
                push = self.struct(f.read(), "SPush")
            self.assertHas(f"float F{i};", push)
            self.assertHasNot(f"float F{i + 1};", push)

class TestDependencyMoves(TestCase) :
    #engine adbad8dd moved vkfw's Render/RenderPipeline to Render/RenderGraph; sample's pycppgen.gen.h kept
    #including the old .gen.h path, because none of sample's own inputs changed and neither did the type list
    def test_a_header_moved_in_a_dependency_moves_in_the_dependents_global_file(self) :
        lib = Project(self.tmp, "lib")
        lib.write("Old/Config.h", """
            //$[[pycppgen]]
            struct SConfig { int A; };
            """)
        self.project.write("App.h", """
            //$[[pycppgen]]
            struct SApp { int B; };
            """)
        lib.run()
        self.project.run("--P../lib")
        self.assertHas("../lib/Old/Config.gen.h", self.project.read("pycppgen.gen.h"))

        os.makedirs(os.path.join(lib.path, "New"))
        os.replace(os.path.join(lib.path, "Old", "Config.h"), os.path.join(lib.path, "New", "Config.h"))
        lib.run()
        self.assertTrue(lib.exists("New/Config.gen.h"))
        self.project.run("--P../lib")
        gen = self.project.read("pycppgen.gen.h")
        self.assertHas("../lib/New/Config.gen.h", gen)
        self.assertHasNot("Old/Config.gen.h", gen)

    def test_a_run_with_nothing_changed_writes_nothing(self) :
        lib = Project(self.tmp, "lib")
        lib.write("Config.h", """
            //$[[pycppgen]]
            struct SConfig { int A; };
            """)
        self.project.write("App.h", """
            //$[[pycppgen]]
            struct SApp { int B; };
            """)
        lib.run()
        self.project.run("--P../lib")
        #the global files are never touched when unchanged, so an old time shows any write
        outputs = ["pycppgen.gen.h", "pycppgen.h"]
        for name in outputs :
            os.utime(os.path.join(self.project.path, name), (1000, 1000))
        appGen = os.path.getmtime(os.path.join(self.project.path, "App.gen.h"))
        result = self.project.run("--P../lib")
        self.assertNotIn("writing", result.stdout)
        self.assertNotIn("skipping", result.stdout)
        self.assertNotIn("global code gen step", result.stdout)
        for name in outputs :
            self.assertEqual(os.path.getmtime(os.path.join(self.project.path, name)), 1000, name)
        self.assertEqual(os.path.getmtime(os.path.join(self.project.path, "App.gen.h")), appGen)

class TestGlobalFiles(TestCase) :
    def test_pycppgen_h_is_not_rewritten_when_it_does_not_change(self) :
        self.project.write("A.h", """
            //$[[pycppgen]]
            struct SA { int A; };
            """)
        self.project.run()
        header = os.path.join(self.project.path, "pycppgen.h")
        os.utime(header, (1000, 1000))
        self.project.write("B.h", """
            //$[[pycppgen]]
            struct SB { int B; };
            """)
        self.project.run()
        self.assertHas("SB", self.project.read("pycppgen.gen.h"))
        self.assertEqual(os.path.getmtime(header), 1000)

    def test_a_deleted_global_file_comes_back(self) :
        self.project.write("A.h", """
            //$[[pycppgen]]
            struct SA { int A; };
            """)
        self.project.run()
        for name in ("pycppgen.gen.h", "pycppgen.h") :
            self.project.remove(name)
            self.project.run()
            self.assertTrue(self.project.exists(name), name)

class TestByName(TestCase) :
    def test_a_full_name_wins_over_an_earlier_short_name(self) :
        self.project.write("A.h", """
            namespace ns {
            //$[[pycppgen]]
            struct Foo { int A; };
            }
            """)
        self.project.write("B.h", """
            //$[[pycppgen]]
            struct Foo { int B; };
            """)
        self.project.run()
        gen = self.project.read("pycppgen.gen.h")
        ctor = gen[gen.index("pycppgen<void>::pycppgen(std::string_view name)") :]
        exact = ctor.index('if (name == "Foo")\n\t{\n\t\tHashCode = typeid(Foo)')
        short = ctor.index('if (name == "Foo")\n\t{\n\t\tHashCode = typeid(ns::Foo)')
        self.assertLess(exact, short)
        self.assertHas("HashCode = 0;", self.project.read("pycppgen.h"))

class TestStaticByName(TestCase) :
    def test_each_type_is_called_once(self) :
        self.project.write("A.h", """
            //$[[pycppgen]]
            struct SA {
                //$[[pycppgen]]
                static void Init() {}
                //$[[pycppgen]]
                static void Shutdown() {}
            };
            """)
        self.project.run()
        gen = self.project.read("pycppgen.gen.h")
        self.assertEqual(gen.count("pycppgen<SA>::call_function(funcName);"), 1)

class TestGeneratedCpp(TestCase) :
    def compile(self, source : str) :
        path = self.project.write("check.cpp", source)
        errors = CompileErrors(path, [self.project.path])
        if errors :
            self.fail("\n".join(errors[:10]))

    def test_an_enum_inside_a_struct_is_reflected(self) :
        self.project.write("Nested.h", """
            #pragma once
            namespace ns {
            //$[[pycppgen]]
            struct SOwner
            {
                //$[[pycppgen flags]]
                enum class EMode : unsigned { A = 1, B = 2 };
                //$[[pycppgen]]
                EMode Mode = EMode::A;
            };
            }
            """)
        self.project.run()
        self.assertHas("struct pycppgen<ns::SOwner::EMode>", self.project.read("Nested.gen.h"))
        self.compile("""
            #include "pycppgen.gen.h"
            bool Check(ns::SOwner::EMode m) {
                return pycppgen<ns::SOwner::EMode>::enum_to_string(m) == "A" && (m & ns::SOwner::EMode::B);
            }
            """)

    def test_a_const_noexcept_function_is_called_on_a_const_object(self) :
        self.project.write("Fn.h", """
            #pragma once
            //$[[pycppgen]]
            struct SFn
            {
                //$[[pycppgen]]
                int Get() const noexcept { return 1; }
            };
            """)
        self.project.run()
        self.compile("""
            #include "pycppgen.gen.h"
            bool Check(const SFn* object) { int result = 0; return pycppgen<SFn>::call_function("Get", object, result); }
            """)

    def test_enum_attributes_are_static(self) :
        self.project.write("E.h", """
            #pragma once
            //$[[pycppgen display=Thing]]
            enum class EThing : int { A, B };
            """)
        self.project.run()
        self.compile("""
            #include "pycppgen.gen.h"
            attribute_map_t Check() { return pycppgen<EThing>::attributes(); }
            """)

    def test_the_by_type_dispatches_compile(self) :
        self.project.write("Types.h", """
            #pragma once
            namespace ns {
            //$[[pycppgen serialize]]
            struct SBase { virtual ~SBase() = default;
                //$[[pycppgen serialize]]
                int A = 1;
            };
            //$[[pycppgen serialize]]
            struct SDerived : SBase {
                //$[[pycppgen serialize]]
                float B = 2;
            };
            }
            """)
        self.project.run()
        self.compile("""
            #include "pycppgen.gen.h"

            struct SJson {
                bool contains(const char*) const { return true; }
                SJson operator[](const char*) const { return {}; }
                template<typename T> operator T() const { return T{}; }
                template<typename T> SJson& operator=(const T&) { return *this; }
            };

            void Check(ns::SBase* object, const ns::SBase* constObject) {
                SJson json;
                pycppgen<void>::parse(json, object);
                pycppgen<void>::dump(json, constObject);
                pycppgen<void>::for_each_var(object, []<typename V>(auto&) {});
                pycppgen<void>::for_each_var(constObject, []<typename V>(const auto&) {});
                pycppgen<void>("SDerived").for_each_var([]<typename V>() {});
            }
            """)

    def test_tagged_private_members_are_left_out(self) :
        self.project.write("Private.h", """
            #pragma once
            //$[[pycppgen]]
            class CPrivate
            {
            public:
                //$[[pycppgen]]
                int Public = 0;
                //$[[pycppgen]]
                void PublicFn() {}
            private:
                //$[[pycppgen]]
                int Hidden = 0;
                //$[[pycppgen]]
                void HiddenFn() {}
                //$[[pycppgen]]
                static void HiddenStatic() {}
            };
            """)
        self.project.run()
        gen = self.project.read("Private.gen.h")
        self.assertHasNot("Hidden", gen)
        self.assertHas("PublicFn", gen)
        self.compile("""
            #include "pycppgen.gen.h"
            bool Check(CPrivate* object) { return pycppgen<CPrivate>::call_function("PublicFn", object); }
            """)

class TestStaleOutput(TestCase) :
    #a generation that ran while a merge rewrote the headers wrote a .gen.h from the header before the merge, just
    #after the new header landed: newer than it, so taken as current from then on (VkFramework #225's members missing)
    def test_a_header_older_than_its_output_but_changed_is_parsed_again(self) :
        header = self.project.write("a.h", """
            //$[[pycppgen]]
            struct S
            {
                //$[[pycppgen serialize]]
                int A;
            };
            """)
        self.project.run()
        self.assertHasNot("get_B_member_variable_info", self.project.read("a.gen.h"))
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct S
            {
                //$[[pycppgen serialize]]
                int A;
                //$[[pycppgen serialize]]
                int B;
            };
            """)
        #the new header older than the output and the cache, as the race left it
        output = os.path.join(self.project.path, "a.gen.h")
        cache = os.path.join(self.project.path, "pycppgen.cache")
        old = min(os.path.getmtime(output), os.path.getmtime(cache)) - 10
        os.utime(header, (old, old))
        self.project.run()
        self.assertHas("get_B_member_variable_info", self.project.read("a.gen.h"))

    def test_a_header_rewritten_with_the_same_mtime_is_parsed_again(self) :
        header = self.project.write("a.h", """
            //$[[pycppgen]]
            struct S
            {
                //$[[pycppgen serialize]]
                int A;
            };
            """)
        before = os.path.getmtime(header)
        self.project.run()
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct S
            {
                //$[[pycppgen serialize]]
                int A;
                //$[[pycppgen serialize]]
                int B;
            };
            """)
        os.utime(header, (before, before))
        self.project.run()
        self.assertHas("get_B_member_variable_info", self.project.read("a.gen.h"))

    def test_an_include_rewritten_with_an_older_mtime_reparses_the_header(self) :
        base = self.project.write("Base.h", """
            #pragma once
            //$[[pycppgen]]
            struct SBase { virtual ~SBase() = default; int A; };
            """)
        self.project.write("Derived.h", """
            #pragma once
            #include "Base.h"
            //$[[pycppgen]]
            struct SDerived : SBase { int B; };
            """)
        self.project.run()
        self.assertHas("virtual pycppgen<SBase>", self.project.read("Derived.gen.h"))
        #the base loses its tag; Derived.h itself does not change, and Base.h's mtime does not pass the cache's
        self.project.write("Base.h", """
            #pragma once
            struct SBase { virtual ~SBase() = default; int A; };
            """)
        old = os.path.getmtime(os.path.join(self.project.path, "pycppgen.cache")) - 10
        os.utime(base, (old, old))
        self.project.run()
        self.assertHasNot("pycppgen<SBase>", self.project.read("Derived.gen.h"))

class TestUnreadTags(TestCase) :
    #a parse libclang gives up on part way through a class (here a macro it does not know) left the tagged members
    #after that point out of the reflection, and the generation went on as if nothing had happened
    def test_a_tag_no_declaration_read_stops_the_generation(self) :
        self.project.write("a.h", """
            //$[[pycppgen]]
            struct S
            {
                //$[[pycppgen serialize]]
                int A;
                UNKNOWN_MACRO(x)
                //$[[pycppgen serialize]]
                int B;
            };
            """)
        result = self.project.run(check=False)
        self.assertNotEqual(result.returncode, 0)
        out = result.stdout + result.stderr
        self.assertHas("tagged declarations were not reflected", out)
        tagOfB = self.project.read("a.h").splitlines().index("    //$[[pycppgen serialize]]", 5) + 1
        self.assertHas(f"a.h({tagOfB}): a tag no declaration read", out)
        self.assertHasNot(f"a.h({tagOfB - 3}): a tag no declaration read", out)	#A's, read

    def test_errors_that_drop_nothing_are_let_through(self) :
        #an include outside the paths given, as some engine headers have: nothing tagged is lost
        self.project.write("a.h", """
            #include "not_on_any_path.h"
            //$[[pycppgen]]
            struct S
            {
                //$[[pycppgen serialize]]
                int A;
            };
            """)
        self.project.run()
        self.assertHas("get_A_member_variable_info", self.project.read("a.gen.h"))

if __name__ == "__main__" :
    unittest.main()
