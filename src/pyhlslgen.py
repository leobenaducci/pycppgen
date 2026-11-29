from common import *

kHlslExtension : Final[str] = "hlsli"
kHlslTypes: Final[list]= ["int", "uint", "float", "half", "bool",  "double", "int64_t", "uint64_t", "float16_t", "int16_t", "uint16_t", "int8_t", "uint8_t"]
kPyHlslVectorTypes: Final[list]= ["int", "uint", "float", "half", "bool", "double", "int64_t", "uint64_t", "int16_t", "uint16_t", "int8_t", "uint8_t"]
kPyHlslMatrixTypes: Final[list]= ["int", "uint", "float", "double", "int64_t", "uint64_t"]

def GenHlslDeclarations() :
    result = "\n"
    for t in kHlslTypes :
        for m in range(2, 5) :
            for n in range(2, 5) :
                result += f"using {t}{m}x{n} = float;\n"
            result += f"using {t}{m} = float;\n"
    result += "using float16_t = float;\n"
    result += "using uint = unsigned int;\n"
    result += "\n"

    return result

def GenVkToHlslMappings() :
    vkToHlsl = {}

    for t in kHlslTypes :
        vkToHlsl[t] = t

    for r in range(2, 5) :
        vkToHlsl[f"ivec{r}"] = f"int{r}"
        vkToHlsl[f"uvec{r}"] = f"uint{r}"
        vkToHlsl[f"vec{r}"] = f"float{r}"
        vkToHlsl[f"hvec{r}"] = f"half{r}"
        vkToHlsl[f"bvec{r}"] = f"bool{r}"
        vkToHlsl[f"dvec{r}"] = f"double{r}"
        vkToHlsl[f"u64vec{r}"] = f"uint64_t{r}"        
        vkToHlsl[f"i64vec{r}"] = f"int64_t{r}"        
        vkToHlsl[f"f16vec{r}"] = f"float16_t{r}"
        vkToHlsl[f"i16vec{r}"] = f"int16_t{r}"
        vkToHlsl[f"u16vec{r}"] = f"uint16_t{r}"
        vkToHlsl[f"i8vec{r}"] = f"int8_t{r}"
        vkToHlsl[f"u8vec{r}"] = f"uint8_t{r}"

        vkToHlsl[f"mat{r}"] = f"float{r}x{r}"
        vkToHlsl[f"imat{r}"] = f"int{r}x{r}"
        vkToHlsl[f"umat{r}"] = f"uint{r}x{r}"
        vkToHlsl[f"hmat{r}"] = f"half{r}x{r}"
        vkToHlsl[f"bmat{r}"] = f"bool{r}x{r}"
        vkToHlsl[f"dmat{r}"] = f"double{r}x{r}"
        vkToHlsl[f"u64mat{r}"] = f"uint64_t{r}x{r}"
        vkToHlsl[f"f16mat{r}"] = f"float16_t{r}x{r}"
        vkToHlsl[f"i16mat{r}"] = f"int16_t{r}x{r}"
        vkToHlsl[f"u16mat{r}"] = f"uint16_t{r}x{r}"
        vkToHlsl[f"i8mat{r}"] = f"int8_t{r}x{r}"
        vkToHlsl[f"u8mat{r}"] = f"uint8_t{r}x{r}"
        for c in range(2, 5) :
            vkToHlsl[f"mat{r}x{c}"] = f"float{r}x{c}"
            vkToHlsl[f"hmat{r}x{c}"] = f"half{r}x{c}"
            vkToHlsl[f"dmat{r}x{c}"] = f"double{r}x{c}"
            vkToHlsl[f"imat{r}x{c}"] = f"int{r}x{c}"
            vkToHlsl[f"umat{r}x{c}"] = f"uint{r}x{c}"
            vkToHlsl[f"bmat{r}x{c}"] = f"bool{r}x{c}"
            vkToHlsl[f"u64mat{r}x{c}"] = f"uint64_t{r}x{c}"
            vkToHlsl[f"f16mat{r}x{c}"] = f"float16_t{r}x{c}"
            vkToHlsl[f"i16mat{r}x{c}"] = f"int16_t{r}x{c}"
            vkToHlsl[f"u16mat{r}x{c}"] = f"uint16_t{r}x{c}"
            vkToHlsl[f"i8mat{r}x{c}"] = f"int8_t{r}x{c}"
            vkToHlsl[f"u8mat{r}x{c}"] = f"uint8_t{r}x{c}"

    return vkToHlsl

kHlslDeclarations : Final[str] = GenHlslDeclarations()
kVkToHlsl : Final[dict] = GenVkToHlslMappings()

kPyhlslgenHeader = """
template<typename T = void> struct pyhlslgen
{
    using type_t = T;
    static constexpr bool is_valid = false;
    static constexpr bool is_primitive = false;
    static constexpr bool is_enum = false;
    static constexpr bool is_bitmask = false;
    static constexpr bool uniform_alignment = false;
    static constexpr bool relaxed_alignment = false;
    static constexpr bool scalar_alignment = false;
    static constexpr char type_name[] = "";
    static constexpr char full_decl[] = "";
    static constexpr char struct_decl[] = "";
    static constexpr char cbuffer_decl[] = "";
    static constexpr char enum_decl[] = "";
};

#ifdef _HLSL_TYPES_DECLARED_
"""

for v in kPyHlslVectorTypes :
    kPyhlslgenHeader += f"""template<> struct pyhlslgen<{v}> {{ using type_t = {v}; static constexpr bool is_valid = true; static constexpr bool is_primitive = true; static constexpr bool scalar_alignment = true; static constexpr char type_name[] = "{v}";  }};\n"""
    for i in range(1, 5) :
        kPyhlslgenHeader += f"""template<> struct pyhlslgen<{v}{i}> {{ using type_t = {v}{i}; static constexpr bool is_valid = true; static constexpr bool is_primitive = true; static constexpr bool scalar_alignment = true; static constexpr char type_name[] = "{v}{i}";  }};\n"""

for v in kPyHlslMatrixTypes :
    for i in range(2, 5) :
        for e in range(2, 5) :
            kPyhlslgenHeader += f"""template<> struct pyhlslgen<{v}{i}x{e}> {{ using type_t = {v}{i}x{e}; static constexpr bool is_valid = true; static constexpr bool is_primitive = true; static constexpr bool scalar_alignment = true; static constexpr char type_name[] = "{v}{i}x{e}";  }};\n"""

kPyhlslgenHeader += "#endif // _HLSL_TYPES_DECLARED_\n"

def RemoveHlsl(var : str) :
    return var.replace("_pyhlslgen_uniform", "").replace("_pyhlslgen_relaxed", "").replace("_pyhlslgen_scalar", "").replace("_pyhlslgen", "")

def IsHlsl(var : str) :
    return var.endswith("_pyhlslgen_uniform") or var.endswith("_pyhlslgen_relaxed") or var.endswith("_pyhlslgen_scalar") or var.endswith("_pyhlslgen")

def GetHlslAlignment(var : str) :
    if var.endswith("_pyhlslgen_uniform") :
        return "uniform"
    if var.endswith("_pyhlslgen_scalar") :
        return "scalar"
    if var.endswith("_pyhlslgen_relaxed") or var.endswith("_pyhlslgen"):
        return "relaxed"
    
    return "NONE"

def PreParseHlsl(varType : str, layout : str, knownStructs : dict = {}) -> tuple[int, str, int, int, int]:

    #match type<n>x<m>[s] patterns
    #libclang may spell an array with a space before the bracket ("float [4]"), as the struct case below allows
    match = re.fullmatch(rf'({"|".join(kHlslTypes)})(\d)?(?:x(\d))?\s*(?:\[(\w+)\])?', varType)
    if match:
        baseType, rows, cols, arraySize = match.groups()

        if rows : rows = int(rows)
        else: rows = 1
        if cols : cols = int(cols)
        else: cols = 1
        if arraySize : arraySize = int(arraySize)
        else: arraySize = 1

        #bool is 4 bytes in HLSL and 1 in C++ (bool2 is glm::bvec2), so the mirror cannot match: unsupported
        if baseType == "bool" :
            return 0, baseType, int(arraySize), int(rows), int(cols)

        #int64_t used to fall through to 4 bytes, and half (16 bit under -enable-16bit-types, vkfw::float16_t
        #in C++) as well
        if baseType in ("uint64_t", "int64_t", "double") :
            size = 8
        elif baseType.find('16_t') != -1 or baseType == "half" :
            size = 2
        else :
            size = 4

        #strict ubo140?
        #if layout == "uniform" : #Rule 1a: Vector types are aligned according to their scalar component type.
        #    vrows = 1
        #    
        #    if arraySize > 1:
        #        if size == 8 :
        #            rows = ((rows + 1) / 2) * 2
        #        elif size == 2 :
        #            return 0, baseType, int(arraySize), int(rows), int(cols)
        #        else :
        #            rows = 4
        #    else :
        #        if size == 8 :
        #            vrows = ((rows + 1) / 2) * 2
        #        elif size == 2 :
        #            vrows = 8
        #        else :
        #            vrows = 4
        #        
        #    if rows > 1 and cols > 1 :
        #        rows = 4
        #        size *= rows * cols
        #    elif rows > 1:
        #        size *= rows
        #    size *= vrows
        #    size /= rows
        if layout == "uniform" :
            if arraySize > 1:
                if size == 8 :
                    #integer division: (2 + 1) / 2 * 2 made a double2 array double3 (32 bytes on the GPU, 24 in C++)
                    rows = ((rows + 1) // 2) * 2
                elif size == 2 :
                    return 0, baseType, int(arraySize), int(rows), int(cols)
                else :
                    rows = 4
            if rows > 1 and cols > 1:
                size *= rows * cols
            elif rows > 1:
                size *= rows
        else :
            if rows > 1 and cols > 1:
                size *= rows * cols
            elif rows > 1:
                size *= rows

        if arraySize:
            size *= arraySize

        return int(size), baseType, int(arraySize), int(rows), int(cols)
    
    # Check if it's a known user-defined struct (with optional array suffix).
    # Strip any _pyhlslgen* suffix from the type name before lookup, since the
    # type spelling from libclang preserves the original C++ name (e.g.
    # "SInner_pyhlslgen") while generatedStructs keys are the cleaned names.
    # libclang may spell array types with a space before the bracket, e.g.
    # "SInner_pyhlslgen [2]", so we allow an optional space.
    userMatch = re.fullmatch(r'(\w+)\s*(?:\[(\w+)\])?', varType)
    if userMatch:
        baseName, arraySize = userMatch.groups()
        cleanName = RemoveHlsl(baseName)
        if cleanName in knownStructs:
            structSize = knownStructs[cleanName][1]  # total size in bytes
            arraySize = int(arraySize) if arraySize else 1
            return structSize * arraySize, cleanName, arraySize, 1, 1

    return 0, "", 1, 1, 1
    
#the shader tools the HLSL layout check runs: PYCPPGEN_DXC / PYCPPGEN_SPIRV_CROSS when set, otherwise
#the Vulkan SDK's copies. On Linux there is usually no SDK, and the build passes both explicitly.
def FindShaderTool(envName : str, sdkName : str) -> str | None :
    explicit = os.getenv(envName)
    if explicit :
        return explicit
    vksdk = os.getenv("VULKAN_SDK")
    if not vksdk :
        return None
    exe = sdkName + (".exe" if os.name == "nt" else "")
    for binDir in ("Bin", "bin") :
        candidate = os.path.join(vksdk, binDir, exe)
        if os.path.exists(candidate) :
            return candidate
    return None

#the compiler that lays the HLSL structs out (PYCPPGEN_LAYOUT_COMPILER): "dxc" (the default: DXC compiles a probe shader,
#spirv-cross reflects it), "slang" (slangc compiles it and reflects it as JSON), or "both" (each, and a struct the two lay out
#differently fails the run, naming the member). A project that compiles its shaders with Slang lays its structs out with it, so
#the C++ side always matches what that compiler reads.
def LayoutCompiler() -> str :
    compiler = (os.getenv("PYCPPGEN_LAYOUT_COMPILER") or "dxc").strip().lower()
    if compiler not in ("dxc", "slang", "both") :
        raise RuntimeError(f"pycppgen: PYCPPGEN_LAYOUT_COMPILER is '{compiler}': dxc, slang or both")
    return compiler

#PYCPPGEN_ALIGN_VECTOR_ARRAYS: when set (to anything but 0), an array of vectors (or of matrices) starts on a 16-byte boundary,
#with padding ahead of it, in every layout but scalar: Slang's byte-address loads fault on a vector array that does not (a uint4
#array at byte 132, say), where DXC reads it. It changes the layout of the structs it pads, so it is a choice, not a default.
def AlignVectorArrays() -> bool :
    value = os.getenv("PYCPPGEN_ALIGN_VECTOR_ARRAYS")
    return bool(value) and value.strip() not in ("0", "")

#what the generated layouts depend on beyond the headers: a change re-lays out every struct (pycppgen.py's cache)
def LayoutSettings() -> str :
    return f"compiler={LayoutCompiler()};align_vector_arrays={int(AlignVectorArrays())}"

#float16 as float16_t, the name the DXC path gives a 16-bit float (spirv-cross's f16vecN), so the two write the same declaration
kSlangScalarTypes : Final[dict] = { "float32" : "float", "float64" : "double", "float16" : "float16_t", "int32" : "int", "uint32" : "uint",
    "int64" : "int64_t", "uint64" : "uint64_t", "int16" : "int16_t", "uint16" : "uint16_t", "int8" : "int8_t", "uint8" : "uint8_t", "bool" : "bool" }

#DXC lays the probe out and spirv-cross reflects it: each member as {name, type, offset, array, array_stride}, its type a Vulkan
#name (vec3), an HLSL scalar, or a generated struct's name
def _LayOutWithDxc(hlslTemp : str, node, hlslLayout : str, vkLayout : str, generatedStructs : dict) -> list :
    dxc = FindShaderTool("PYCPPGEN_DXC", "dxc")
    spirvCross = FindShaderTool("PYCPPGEN_SPIRV_CROSS", "spirv-cross")
    if dxc is None or spirvCross is None :
        #used to test VULKAN_SDK against "", which getenv never returns, and then fail on "None\\bin\\dxc.exe"
        raise RuntimeError("pycppgen: dxc and spirv-cross are needed to lay out HLSL structs; set VULKAN_SDK, or PYCPPGEN_DXC and PYCPPGEN_SPIRV_CROSS")

    #a folder of its own: the files used to be tmp__<struct>.tmp_hlsl in the working directory, where the
    #worker threads laying out two structs of the same name (in different namespaces or headers) overwrote
    #each other's shader
    with tempfile.TemporaryDirectory(prefix="pycppgen_hlsl_") as tmpDir :
        fileName = os.path.join(tmpDir, f"{node[ENode.Name]}.hlsl")
        with open(fileName, "wt", encoding="utf-8") as file:
            file.write(hlslTemp)

        #one list element per argument: Windows joins the list back into a command line, so "-T cs_6_2" used
        #to work there, but elsewhere it reaches dxc as a single argument with the profile " cs_6_2"
        result = subprocess.run([dxc, "-spirv", "-fspv-target-env=vulkan1.3", "-fspv-reflect", vkLayout, "-enable-16bit-types", "-T", "cs_6_2", "-E", "main", "-Fo", f"{fileName}.spv", fileName], capture_output=True)

        #a failure fails the run. it used to drop the struct from the .gen.hlsli and carry on, so the build
        #broke later, or not at all if nothing used the struct yet; and any warning on stderr dropped it too
        if result.returncode != 0 :
            raise RuntimeError(f"dxc failed laying out {node[ENode.Name]}:\n{result.stderr.decode(errors='replace')}\n{hlslTemp}")
        if result.stderr :
            atomic_print(f"dxc, laying out {node[ENode.Name]}: {result.stderr.decode(errors='replace')}")

        result = subprocess.run([spirvCross, f"{fileName}.spv", "--reflect", "--hlsl", "--hlsl-enable-16bit-types"], capture_output=True)
        if result.returncode != 0 :
            raise RuntimeError(f"spirv-cross failed reflecting {node[ENode.Name]}:\n{result.stderr.decode(errors='replace')}")
        if result.stderr :
            atomic_print(f"spirv-cross, reflecting {node[ENode.Name]}: {result.stderr.decode(errors='replace')}")

    parsed = json.loads(result.stdout.decode())

    #the exact name: this used to be a substring match, which could pick a nested struct whose name starts
    #with this one's (SLightData for SLight) and lay this struct out as that one
    expectedName = f"type.ConstantBuffer.{node[ENode.Name]}" if hlslLayout == "uniform" else node[ENode.Name]
    expectedType = next((t for t in parsed["types"].values() if t["name"] == expectedName), None)

    if expectedType == None :
        raise RuntimeError(f"spirv-cross did not reflect {expectedName}, laying out {node[ENode.Name]}")

    members = []
    for member in expectedType["members"] :
        typeName = member["type"]
        # Resolve spirv-cross type ID to actual name (e.g. "_7" -> "SInner")
        if typeName not in kVkToHlsl and typeName in parsed["types"] :
            cleanName = RemoveHlsl(parsed["types"][typeName]["name"])
            if cleanName in generatedStructs :
                typeName = cleanName
        entry = { "name" : member["name"], "type" : typeName, "offset" : int(member["offset"]) }
        if "array" in member :
            entry["array"] = list(member["array"])
        if "array_stride" in member :
            entry["array_stride"] = int(member["array_stride"])
        members.append(entry)
    return members

def _SlangTypeName(t : dict, generatedStructs : dict) -> str :
    kind = t["kind"]
    if kind == "scalar" :
        return kSlangScalarTypes[t["scalarType"]]
    if kind == "vector" :
        return f"{_SlangTypeName(t['elementType'], generatedStructs)}{t['elementCount']}"
    if kind == "matrix" :
        return f"{_SlangTypeName(t['elementType'], generatedStructs)}{t['rowCount']}x{t['columnCount']}"
    if kind == "struct" :
        return RemoveHlsl(t["name"])
    raise RuntimeError(f"pycppgen: a member of kind {kind} that the Slang layout does not read")

#slangc lays the probe out and reflects it as JSON: the members as _LayOutWithDxc gives them, with HLSL type names
def _LayOutWithSlang(hlslTemp : str, node, hlslLayout : str, vkLayout : str, generatedStructs : dict) -> list :
    slangc = FindShaderTool("PYCPPGEN_SLANGC", "slangc")
    if slangc is None :
        raise RuntimeError("pycppgen: slangc is needed to lay out HLSL structs with Slang; set PYCPPGEN_SLANGC, or VULKAN_SDK")

    with tempfile.TemporaryDirectory(prefix="pycppgen_slang_") as tmpDir :
        fileName = os.path.join(tmpDir, f"{node[ENode.Name]}.hlsl")
        with open(fileName, "wt", encoding="utf-8") as file:
            file.write(hlslTemp)
        reflection = f"{fileName}.json"
        result = subprocess.run([slangc, "-lang", "hlsl", "-target", "spirv", "-profile", "spirv_1_6", vkLayout, "-entry", "main", "-stage", "compute",
                                 "-o", f"{fileName}.spv", "-reflection-json", reflection, fileName], capture_output=True)
        if result.returncode != 0 or not os.path.exists(reflection) :
            raise RuntimeError(f"slangc failed laying out {node[ENode.Name]}:\n{result.stderr.decode(errors='replace')}\n{hlslTemp}")
        with open(reflection, "rt", encoding="utf-8") as file :
            parsed = json.load(file)

    parameter = next((p for p in parsed.get("parameters", []) if p.get("name") == "inBuffer"), None)
    if parameter is None :
        raise RuntimeError(f"slangc did not reflect inBuffer, laying out {node[ENode.Name]}")
    bufferType = parameter["type"]
    structType = bufferType.get("elementType") if bufferType.get("kind") == "constantBuffer" else bufferType.get("resultType")
    if structType is None or structType.get("kind") != "struct" :
        raise RuntimeError(f"slangc reflected inBuffer as {bufferType.get('kind')}, laying out {node[ENode.Name]}")

    members = []
    for field in structType["fields"] :
        t = field["type"]
        entry = { "name" : field["name"], "offset" : int(field["binding"]["offset"]) }
        if t["kind"] == "array" :
            dims = []
            stride = int(t.get("uniformStride", 0))
            while t["kind"] == "array" :
                dims.append(int(t["elementCount"]))
                t = t["elementType"]
            entry["array"] = dims
            entry["array_stride"] = stride
        entry["type"] = _SlangTypeName(t, generatedStructs)
        members.append(entry)
    return members

#the members of the probe's struct, from the compiler LayoutCompiler names; with "both", from each, and they must agree
def LayOutStruct(hlslTemp : str, node, hlslLayout : str, vkLayout : str, generatedStructs : dict) -> list :
    compiler = LayoutCompiler()
    if compiler == "dxc" :
        return _LayOutWithDxc(hlslTemp, node, hlslLayout, vkLayout, generatedStructs)
    if compiler == "slang" :
        return _LayOutWithSlang(hlslTemp, node, hlslLayout, vkLayout, generatedStructs)

    dxcMembers = _LayOutWithDxc(hlslTemp, node, hlslLayout, vkLayout, generatedStructs)
    slangMembers = _LayOutWithSlang(hlslTemp, node, hlslLayout, vkLayout, generatedStructs)
    #the type names are each compiler's own spelling (vec3 / float3): what must agree is where each member is
    def placement(m) :
        return (m["name"], m["offset"], tuple(m.get("array", [])), m.get("array_stride"))
    if [placement(m) for m in dxcMembers] != [placement(m) for m in slangMembers] :
        lines = []
        for d, sl in zip(dxcMembers, slangMembers) :
            if placement(d) != placement(sl) :
                lines.append(f"  {d['name']}: DXC offset {d['offset']} stride {d.get('array_stride')}, Slang {sl['name']} offset {sl['offset']} stride {sl.get('array_stride')}")
        if len(dxcMembers) != len(slangMembers) :
            lines.append(f"  DXC has {len(dxcMembers)} members, Slang {len(slangMembers)}")
        raise RuntimeError(f"HLSL layout of {node[ENode.Name]} ({hlslLayout}): DXC and Slang disagree\n" + "\n".join(lines))
    return dxcMembers

#codegen: emit a hlsl node
def CodeGenHlslNode(hlslCode, node, generatedStructs : dict = {}) -> str:

    hlslLayout = node[ENode.HlslLayout]

    nameSizeMap = {}
    member = ""
    memberIsStruct = False

    # Collect nested user-struct dependencies to prepend to the synthetic shader
    nestedDefs = ""
    alreadyPrepended = set()

    structFields = ""
    if ENode.Variables in node :
        for _, var in node[ENode.Variables].items() :
            
            size, baseType, arraySize, rows, cols = PreParseHlsl(var[ENode.Type], hlslLayout, generatedStructs)
            
            nameSizeMap[var[ENode.Name]] = size

            # Build the field declaration for the synthetic HLSL shader
            isUserStruct = size > 0 and baseType in generatedStructs
            if isUserStruct :
                # User-defined struct member: emit as "StructName varName[N];"
                newDecl = f"\t{baseType}\t"
            else :
                newDecl = f"\t{baseType}"
                if rows > 1:
                    newDecl += f"{rows}"
                if cols > 1:
                    newDecl += f"x{cols}"
                else :
                    newDecl += f"\t"

            newDecl += f"\t{var[ENode.Name]}"
            if arraySize and int(arraySize) > 1:
                newDecl += f"[{arraySize}]"

            if size == 0 :
                #an error, not a warning: the member used to be dropped from both the HLSL and the C++ struct,
                #which still agreed with each other, so nothing failed until code used the missing field
                hint = " (bool is 4 bytes in HLSL and 1 in C++: use uint)" if baseType == "bool" else ""
                raise RuntimeError(f"HLSL Error: Unsupported type {var[ENode.Type]} of {var[ENode.Name]} in {node[ENode.Name]}{hint}")

            # Prepend the nested struct's HLSL definition if not already done
            if isUserStruct and baseType not in alreadyPrepended:
                nestedDefs += generatedStructs[baseType][0]
                alreadyPrepended.add(baseType)

            #the member the synthetic shader copies, so that the buffer is used: a plain one when there is
            #one, since DXC emits invalid SPIR-V copying a nested struct out of a ConstantBuffer
            if member == "" or (memberIsStruct and not isUserStruct) :
                member = var[ENode.Name]
                memberIsStruct = isUserStruct
                if arraySize > 1 :
                    member += "[0]"

            structFields += newDecl + ";\n"

    hlslTemp = nestedDefs + f"struct {node[ENode.Name]}\n{{\n" + structFields + "};\n"

    if hlslLayout == "uniform" :
        hlslTemp += f"ConstantBuffer<{node[ENode.Name]}> inBuffer;\n"
    elif hlslLayout == "scalar" :
        hlslTemp += f"RWStructuredBuffer<{node[ENode.Name]}> inBuffer;\n"
    elif hlslLayout == "relaxed" :
        hlslTemp += f"StructuredBuffer<{node[ENode.Name]}> inBuffer;\n"

    hlslTemp += f"RWStructuredBuffer<{node[ENode.Name]}> outBuffer;\n"
    hlslTemp += "\n"
    hlslTemp += "[numthreads(1,1,1)]\n"
    hlslTemp += "void main(uint d : SV_DispatchThreadId) {\n"
    hlslTemp += f"\toutBuffer[d].{member} = inBuffer"
    if hlslLayout != "uniform" :
        hlslTemp += "[0]"
    hlslTemp += f".{member};\n}}\n"
    
    if hlslLayout == "scalar" :
        vk_layout = "-fvk-use-scalar-layout"
    else :
        vk_layout = "-fvk-use-dx-layout"

    members = LayOutStruct(hlslTemp, node, hlslLayout, vk_layout, generatedStructs)

    #PYCPPGEN_ALIGN_VECTOR_ARRAYS: a vector (or matrix) array that does not start on 16 bytes gets padding ahead of it in the
    #probe, which is laid out again; the padding is in the struct the generated code declares (applyPad, below)
    if AlignVectorArrays() and hlslLayout != "scalar" :
        padded = hlslTemp
        for attempt in range(len(members)) :
            #an array of vectors or matrices, or of a generated struct whose size is a multiple of 16 (vectors inside, as a rule)
            misaligned = next((m for m in members if "array" in m and m["offset"] % 16 != 0
                               and ((m["type"] not in generatedStructs and re.fullmatch(r"\w+?\d(x\d)?", kVkToHlsl.get(m["type"], m["type"])))
                                    or (m["type"] in generatedStructs and generatedStructs[m["type"]][1] % 16 == 0))), None)
            if misaligned is None :
                break
            pad = 16 - misaligned["offset"] % 16
            padDecl = f"\tuint _align{attempt}_{node[ENode.Name]}[{pad // 4}];\n" if pad % 4 == 0 else f"\tuint16_t _align{attempt}_{node[ENode.Name]}[{pad // 2}];\n"
            declPattern = re.compile(rf"^(\t[^\n;]*\t{re.escape(misaligned['name'])}\[)", re.M)
            if not declPattern.search(padded) :
                raise RuntimeError(f"pycppgen: could not find {misaligned['name']} in the probe of {node[ENode.Name]} to align it")
            padded = declPattern.sub(lambda match : padDecl + match.group(1), padded, count=1)
            members = LayOutStruct(padded, node, hlslLayout, vk_layout, generatedStructs)
        #the probe's padding members are not the struct's: the gap they leave is padded below like any other. By their exact
        #name, so a member of the struct's own that starts with _align stays
        alignName = re.compile(rf"_align\d+_{re.escape(node[ENode.Name])}")
        members = [m for m in members if not alignName.fullmatch(m["name"])]

    offset = 0
    padNum = 0
    size = 0

    cppNodeName : str = node[ENode.FullName][len(node[ENode.Namespace]):].lstrip('::').replace("::", "_")

    hlslResult = ""

    def applyPad(padSize : int) :
        nonlocal offset, padNum, hlslResult
        while padSize > 0 :
            pad = min(padSize, 16)
            if pad % 4 != 0 :
                newDecl = f"\tuint16_t{pad >> 1} _pad{padNum}_{node[ENode.Name]};"
            else :
                newDecl = f"\tuint{pad >> 2} _pad{padNum}_{node[ENode.Name]};"
            while (len(newDecl.replace("\t", "    ")) / 4) * 4 < 40 : newDecl += '\t'
            newDecl += f"// Offset: {offset} - Size: {pad}\n"
            padNum = padNum + 1
            offset = offset + int(pad)
            padSize -= pad
            hlslResult += newDecl

    for member in members:

        #a member the GPU puts before the end of the previous one cannot be mirrored in C++, whose members do
        #not overlap. this used to pad by the absolute difference, which shifted every later member of the
        #C++ struct away from where the GPU reads it
        if int(member["offset"]) < offset :
            raise RuntimeError(f"HLSL layout of {node[ENode.Name]}: {member['name']} is at offset {member['offset']} on the GPU but "
                               f"{offset} in C++; the C++ struct cannot match ({hlslLayout} layout)")

        if offset != member["offset"] and hlslLayout != "scalar":
            applyPad(int(member["offset"]) - offset)

        #an array whose GPU stride is not its C++ element size reads every element but the first from the
        #wrong place: a uniform buffer's 16-byte array elements, say, which the declaration did not widen
        if "array_stride" in member :
            elementSize = int(nameSizeMap[member["name"]]) // math.prod(member["array"])
            if int(member["array_stride"]) != elementSize :
                raise RuntimeError(f"HLSL layout of {node[ENode.Name]}: {member['name']} has an array stride of {member['array_stride']} bytes "
                                   f"on the GPU but {elementSize} in C++ ({hlslLayout} layout); use an element of the stride's size")

        newDecl = "\t"

        memberTypeName = member["type"]
        newDecl += kVkToHlsl.get(memberTypeName, memberTypeName)

        newDecl += f" {member["name"]}"

        if "array" in member:
            for a in member["array"]:
                newDecl += f"[{a}]"

        newDecl += ";"

        while (len(newDecl.replace("\t", "    ")) / 4) * 4 < 40 : newDecl += '\t'

        size = int(nameSizeMap[member["name"]])
        hlslResult += f"{newDecl}// Offset: {offset} - Size: {size}\n"
            
        offset += size

    uniform_alignment = True if hlslLayout == "uniform" else False
    scalar_alignment = True if hlslLayout == "scalar" else False

    if not uniform_alignment and not scalar_alignment :
        if offset % 16 != 0 :
            applyPad(16 - offset % 16)

    hlslResult = f"""
struct {cppNodeName}
{{
{hlslResult}}}; // Size: {offset}
"""
    
    hlslDecl = f"""
#ifndef __{cppNodeName.upper()}_DECL__
#define __{cppNodeName.upper()}_DECL__

{hlslResult}

#endif //__{cppNodeName.upper()}_DECL__
"""
    
    openNamespaces = ""
    closeNamespaces = ""
    if node[ENode.Namespace] != "" :
        for ns in node[ENode.Namespace].split('::') :
            openNamespaces += f"namespace {ns} {{\n"
            closeNamespaces += '}\n'
    #the struct lives in its namespace, but the pyhlslgen specialization must not: an explicit
    #specialization belongs to a namespace enclosing the template's, which is the global one. MSVC
    #accepted it inside, GCC and Clang do not -- so the namespace is closed first, and the type qualified
    qualifiedName = f"{node[ENode.Namespace]}::{cppNodeName}" if node[ENode.Namespace] != "" else cppNodeName
    result = f"""
#ifndef __{cppNodeName.upper()}_DECL__
#define __{cppNodeName.upper()}_DECL__

#ifdef __cplusplus
{openNamespaces}
{hlslResult}
{closeNamespaces}
template<> struct pyhlslgen<{qualifiedName}>
{{
    using type_t = {qualifiedName};
    static constexpr bool is_valid = true;
    static constexpr bool is_primitive = false;
    static constexpr bool uniform_alignment = {"true" if uniform_alignment else "false"};
    static constexpr bool relaxed_alignment = {"true" if not uniform_alignment and not scalar_alignment else "false"};
    static constexpr bool scalar_alignment = {"true" if scalar_alignment else "false"};
    static constexpr char type_name[] = "{cppNodeName}"; 
    static constexpr char struct_decl[] = R"-({hlslDecl})-"; 
    static constexpr char uniform_decl[] = R"-({hlslResult.replace(f"struct {cppNodeName}", f"cbuffer {cppNodeName}_")})-";
}};
#else
{hlslResult}
#endif //__cplusplus
#endif //__{cppNodeName.upper()}_DECL__
"""

    # Register this struct so subsequent structs can use it as a member type
    generatedStructs[node[ENode.Name]] = (hlslResult, offset)

    return hlslCode + result

#int for a signed underlying type, uint otherwise. only "int", "signed" and "signed int" used to count as
#signed, so an int32_t, short or int8_t enum wrote its negative values into uint constants
def _GetHlslEnumType(underlyingType : str) -> str:
    t = underlyingType.replace("std::", "").strip()
    if t.startswith("unsigned") or t.startswith("uint") or t in ("bool", "char8_t", "char16_t", "char32_t", "wchar_t") :
        return "uint"
    return "int"

def CodeGenHlslEnumNode(hlslCode : str, node) -> str:
    enumName  = node[ENode.Name]
    fullName  = node[ENode.FullName]
    namespace = node[ENode.Namespace]
    #"flags" is the spelling pycppgen.py generates the operators for; "bitmask" is the older one
    attributes = node.get(ENode.Attributes, {})
    isBitmask = "flags" in attributes or "bitmask" in attributes
    hlslType  = _GetHlslEnumType(node.get(ENode.UnderlyingType, "unsigned"))

    cppNodeName : str = fullName[len(namespace):].lstrip('::').replace("::", "_")
    guardMacro = f"__{cppNodeName.upper()}_ENUM_DECL__"

    constantsBlock = ""
    if ENode.EnumValues in node:
        for valueName, valueData in node[ENode.EnumValues].items():
            constantsBlock += f"static const {hlslType} {enumName}_{valueName} = {valueData['value']};\n"

    openNamespaces = ""
    closeNamespaces = ""
    if namespace:
        for ns in namespace.split('::'):
            openNamespaces  += f"namespace {ns} {{\n"
            closeNamespaces += "}\n"

    result = f"""
#ifndef {guardMacro}
#define {guardMacro}

#ifdef __cplusplus
template<> struct pyhlslgen<{fullName}>
{{
    using type_t = {fullName};
    static constexpr bool is_valid     = true;
    static constexpr bool is_primitive = false;
    static constexpr bool is_enum      = true;
    static constexpr bool is_bitmask   = {"true" if isBitmask else "false"};
    static constexpr char type_name[]  = "{enumName}";
    static constexpr char enum_decl[]  = R"-({constantsBlock})-";
}};
#else
{constantsBlock}
#endif //__cplusplus
#endif //{guardMacro}
"""
    return hlslCode + result

def get_final_hlsl_conent(hlslCode : str, hlslFile : str) :

    return f"""
////////////////////////////////
//{pathlib.Path(hlslFile).name}

#pragma once

{hlslCode}

//{pathlib.Path(hlslFile).name}
////////////////////////////////
"""
