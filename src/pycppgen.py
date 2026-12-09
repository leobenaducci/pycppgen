import clang.cindex
import hashlib
import traceback
from clang.cindex import CursorKind
from clang.cindex import AccessSpecifier
from pyhlslgen import *
from common import *

def TLS() -> TLS_Data:
    try:
        return _ctx.get()
    except LookupError:
        data = TLS_Data()
        _ctx.set(data)
        return data

_ctx: contextvars.ContextVar[TLS_Data] = contextvars.ContextVar("tls")

FilesWithPyCppGenTag = dict()
FilesWithPyHlslGenTag = dict()
TLS_Dict = {}

#split the text of an annotation into (key, value) pairs.
#
#   key;key=value;key="value"
#
#attributes are separated by `;`, and a key ends at the first `=`. an unquoted value runs to the next `;`
#and is stripped, so it cannot contain one. a value that starts with `"` runs to the closing `"` and may
#contain `;` and `=`; inside it `\"` is a quote and `\\` a backslash. a key with no `=` has the value "".
#
#every annotation that parsed before parses the same: an unquoted value is read as it was, except that a
#second `=` is now part of the value instead of cutting it there, and empty attributes (`;;`) are skipped.
def SplitAttributes(text : str) -> list :
    result = []
    i = 0
    n = len(text)
    while i < n :
        j = i
        while j < n and text[j] not in ";=" :
            j += 1
        key = text[i:j].strip()
        value = ""

        if j < n and text[j] == "=" :
            j += 1
            k = j
            while k < n and text[k] in " \t" :
                k += 1

            if k < n and text[k] == '"' :
                k += 1
                chars = []
                while k < n and text[k] != '"' :
                    if text[k] == "\\" and k + 1 < n and text[k + 1] in "\"\\" :
                        k += 1
                    chars.append(text[k])
                    k += 1
                value = "".join(chars)
                #anything between the closing quote and the next `;` is ignored
                while k < n and text[k] != ";" :
                    k += 1
            else :
                while k < n and text[k] != ";" :
                    k += 1
                value = text[j:k].strip()
            j = k

        if key != "" :
            result.append((key, value))
        i = j + 1

    return result

#a key or value as the inside of a C++ string literal
def CppStringEscape(text) -> str :
    return str(text).replace("\\", "\\\\").replace("\"", "\\\"")

#the tokens of a declaration's parent, and the index of each by its source offset. ParseComments runs
#several times for every declaration, and used to re-read the parent's tokens and scan them linearly
#each time: quadratic in the size of a struct or file, and Python-bound, so the worker threads could
#not overlap it. a 400-member struct took seconds; the whole engine took minutes.
#
#the parent of a declaration at global scope is the translation unit, whose tokens are those of the file
#being parsed. a global declaration from an included header (a base class, say) is not among them, so
#the tokens of its own file are read instead; it used to find no tag on it, and a reflected base class at
#global scope in another header was never recorded as a parent.
def GetParentTokens(parent, cursor) :
    otherFile = None
    if parent.kind == CursorKind.TRANSLATION_UNIT and cursor.location.file is not None :
        name = cursor.location.file.name
        if ResolvePath(name) != ResolvePath(parent.spelling) and os.path.exists(name) :
            otherFile = cursor.location.file

    if otherFile is not None :
        key = (otherFile.name, 0, -1)
    else :
        start = parent.extent.start
        end = parent.extent.end
        key = (str(start.file), start.offset, end.offset)

    cache = TLS().TokenCache
    if key not in cache :
        if otherFile is not None :
            tu = cursor.translation_unit
            extent = clang.cindex.SourceRange.from_locations(
                clang.cindex.SourceLocation.from_offset(tu, otherFile, 0),
                clang.cindex.SourceLocation.from_offset(tu, otherFile, os.path.getsize(otherFile.name)))
            tokens = list(tu.get_tokens(extent=extent))
        else :
            tokens = list(parent.get_tokens())
        indexByOffset = {}
        for i, t in enumerate(tokens) :
            indexByOffset.setdefault(t.extent.start.offset, i)
        cache[key] = (tokens, indexByOffset)
    return cache[key]

#try to parse the comments before or after the cursor (hacky but, cursor.raw_comments isn't working as expected)
def ParseComments(cursor, kind : str = EParseComments.BeforeDecl):
    try:
        preDeclComments = not kind in ParseCommentsMode or ParseCommentsMode[kind] == EParseComments.BeforeDecl
        parent = cursor.semantic_parent

        tokens, tokenIndexByOffset = GetParentTokens(parent, cursor)
        cursorTokens = list(cursor.get_tokens())
        if len(cursorTokens) == 0 :
            return {}

        #locate the cursor's own tokens inside the parent's token list by source offset, a line
        #number isn't enough to tell two declarations sharing a line apart
        def IndexOfToken(token) :
            offset = token.extent.start.offset
            if offset not in tokenIndexByOffset :
                raise StopIteration
            return tokenIndexByOffset[offset]

        if preDeclComments:
            firstTokenIndex = IndexOfToken(cursorTokens[0])
            lastTokenIndex = firstTokenIndex
            while firstTokenIndex > 0 and tokens[firstTokenIndex - 1].kind == clang.cindex.TokenKind.COMMENT:
                #a comment that trails the previous declaration on its line is that one's (`int A; //$[[...]]`):
                #it used to be read as the annotation of the next declaration, which got A's tag
                comment = tokens[firstTokenIndex - 1]
                if firstTokenIndex >= 2 :
                    before = tokens[firstTokenIndex - 2]
                    if before.kind != clang.cindex.TokenKind.COMMENT and before.extent.end.line == comment.location.line :
                        break
                firstTokenIndex -= 1
        else:
            #only a comment trailing this declaration on its own last line belongs to it, otherwise
            #every declaration would pick up the next tagged one further down the parent
            lastCursorToken = cursorTokens[-1]
            trailingLine = lastCursorToken.location.line
            firstTokenIndex = IndexOfToken(lastCursorToken) + 1

            #step over the separator that closes the declaration (, or ;) before the comment
            while firstTokenIndex < len(tokens) and tokens[firstTokenIndex].location.line == trailingLine and tokens[firstTokenIndex].spelling in [",", ";"]:
                firstTokenIndex += 1

            lastTokenIndex = firstTokenIndex
            while lastTokenIndex < len(tokens) and tokens[lastTokenIndex].kind == clang.cindex.TokenKind.COMMENT and tokens[lastTokenIndex].location.line == trailingLine:
                lastTokenIndex += 1

    except StopIteration as e:
        return {}
    except clang.cindex.LibclangError as e:
        if DebugMode:
            atomic_print(f"ParseComments error: {str(e)}")
        return {}
    
    attribs = ""
    if firstTokenIndex != -1 and lastTokenIndex != -1 :
        for t in tokens[firstTokenIndex:lastTokenIndex] :
            if t.kind == clang.cindex.TokenKind.COMMENT :
                attribs += t.spelling + "\n"
                #what RefuseUnreadTags checks the header's tags against
                if "[[pycppgen" in t.spelling and t.location.file is not None and hasattr(TLS(), "ReadTagLines") :
                    TLS().ReadTagLines.add((ResolvePath(t.location.file.name), t.location.line))

    result = {}
    oneMatch = False
    excluded = False

    COMMENT_REGEX = re.compile(r".*\$\[\[pycppgen(?>(?>[\s;]+((?>\s|\w|\W)*)\]\])|(?>\]\]))", flags=re.IGNORECASE | re.MULTILINE)
    for line in attribs.splitlines() :
        m = COMMENT_REGEX.match(line)
        if m == None : continue
        oneMatch = True

        if m.groups() == None : continue

        comments = ""
        for g in m.groups() :
            if g != None and len(g) > 0:
                comments += g

        if len(comments) == 0 : continue

        for key, value in SplitAttributes(comments) :
            #`exclude` and `exclude=<anything but false or 0>` leave the declaration out. it used to be stored
            #as include="False" and then overwritten with include=True below, so it never excluded anything
            if key.lower() == EGlobals.kExclude : excluded = value.lower() not in ("false", "0")
            else : result[key] = value

    if oneMatch :
        result[EGlobals.kInclude] = not excluded

    return result
    
def GetScope(cursor, accum : str = "") :
    if cursor.semantic_parent and not cursor.semantic_parent.kind.is_translation_unit() :
        if accum != "" :
            accum = "::" + accum
        accum = str(cursor.semantic_parent.canonical.spelling) + accum
        return GetScope(cursor.semantic_parent.canonical, accum)
    
    return accum

def RemoveHlsl(var : str) :
    return var.replace("_pyhlslgen_uniform", "").replace("_pyhlslgen_relaxed", "").replace("_pyhlslgen_scalar", "").replace("_pyhlslgen", "")

#scoped cursor name
def GetFullName(cursor, removePyhlsl : bool = True) :
    accum = str(cursor.displayname)

    if removePyhlsl :
        accum = RemoveHlsl(accum)

    return GetScope(cursor, accum)

#append the current node to it's parent and optionally (appendToList) to the global list
def AppendToStackTop(node, node_type : str, appendToList : bool = False) :    
    if not node_type in TLS().NodeStack[-1]:
        TLS().NodeStack[-1][node_type] = dict()

    TLS().NodeStack[-1][node_type][node[ENode.FullName]] = node

    if appendToList :
        TLS().NodeList[node[ENode.FullName]] = node

#common node push code
def ParseNode(cursor, kind : str = EGlobals.kInvalid) :
    node = dict()
    node[ENode.Name] = RemoveHlsl(str(cursor.spelling))
    node[ENode.FullName] = GetFullName(cursor)
    node[ENode.Kind] = kind
    if kind == EKind.ClassTemplate :
        node[ENode.Type] = node[ENode.FullName]
    else :
        node[ENode.Type] = str(cursor.type.spelling)
    node[ENode.Access] = str(cursor.access_specifier)
    node[ENode.Scope] = GetScope(cursor)
    node[ENode.Attributes] = ParseComments(cursor, kind)
    node[ENode.Namespace] = ""
    node[ENode.Namespaces] = {}
    node[ENode.Const] = cursor.type != None and cursor.type.is_const_qualified() or cursor.is_const_method()

    ns_parent = cursor.semantic_parent
    while ns_parent :
        if ns_parent.kind == CursorKind.NAMESPACE :
            node[ENode.Namespace] = ns_parent.spelling + "::" + node[ENode.Namespace]
        ns_parent = ns_parent.semantic_parent

    if node[ENode.Namespace].endswith("::") :
        node[ENode.Namespace] = node[ENode.Namespace][:-2]

    return node

def PushNode(cursor, kind : str = EGlobals.kInvalid) :
    node = ParseNode(cursor, kind)
    node[ENode.Cpp] = True
    TLS().NodeStack.append(node)
    return TLS().NodeStack[-1]

#common node pop code
def PopNode() :
    TLS().NodeStack = TLS().NodeStack[:-1]

#parse a function cursor
def ParseFunction(cursor, isFreeFunction : bool = False) :

    #TODO: support operators and functions with special characters
    if re.fullmatch("[a-zA-Z0-9_-_]+", cursor.spelling) == None:
        return

    #push this function to it's parent
    node = PushNode(cursor, EKind.Function)
    node[ENode.FullName] = node[ENode.FullName][:node[ENode.FullName].find("(")]

    #get the return type
    node[ENode.ReturnType] = cursor.result_type.spelling

    #and parameters
    node[ENode.Parameters] = dict()
    for child in cursor.get_children() :
        if child.kind == CursorKind.PARM_DECL:
            param = PushNode(child, EKind.Parameter)
            param[ENode.DefaultValue] = ParseDefaultValue(child)
            PopNode()

            #append parameter to parent (function)
            AppendToStackTop(param, ENode.Parameters)

    PopNode()

    #append function to parent (struct/class/namespace/translation_unit)
    if isFreeFunction : 
        node[ENode.Kind] = EKind.FreeFunction
        AppendToStackTop(node, ENode.FreeFunctions, True)
    elif cursor.storage_class == clang.cindex.StorageClass.STATIC :
        AppendToStackTop(node, ENode.StaticFunctions)
    else :
        AppendToStackTop(node, ENode.Functions)

    return node

#@todo
def ParseDefaultValue(cursor) :

    for child in cursor.get_children() :
        """
        if child.kind == CursorKind.TYPE_REF:
            result += f"{child.spelling}("
            for it in child.get_children() :
                result = it.spelling + ", "
            result = result[:-2]
            result += ")"
            return result

        if child.kind in [CursorKind.INTEGER_LITERAL, CursorKind.FLOATING_LITERAL, CursorKind.STRING_LITERAL, CursorKind.CHARACTER_LITERAL]:
            tokens = list(child.get_tokens())
            if len(tokens) == 1:
               return tokens[0].spelling
        """
       
    return ""


#parse variable or class/struct field
def ParseVar(cursor, isFreeVariable : bool = False):

    node = PushNode(cursor, EKind.Variable)
    PopNode()

    node[ENode.DefaultValue] = ParseDefaultValue(cursor)

    if isFreeVariable : 
        node[ENode.Kind] = EKind.FreeVariable
        AppendToStackTop(node, ENode.FreeVariables, True)
    elif cursor.storage_class == clang.cindex.StorageClass.STATIC :
        AppendToStackTop(node, ENode.StaticVariables)
    else :
        AppendToStackTop(node, ENode.Variables)
    
    return node

#Is this method name one of a net_machine struct's machine hooks? The shapes come from vkfw's networking
#plan (step 4e-6, section F): Enter<M>_<S>, Leave<M>_<S>, Tick<M>_<S> and Look<M>, M the machine member's
#name. Only the spelling is matched here -- whether a name is a state the machine has is vkfw's content
#check at registration; a method matching none of these stays out unless it carries a tag itself.
def IsMachineHookName(name : str, machineFields : list) -> bool :
    for machine in machineFields :
        if name == "Look" + machine :
            return True
        for verb in ("Enter", "Leave", "Tick") :
            head = verb + machine + "_"
            if name.startswith(head) and len(name) > len(head) and name[len(head):].isidentifier() :
                return True
    return False

#parse struct/class
def ParseStruct(cursor, isHlslDecl : bool = False) :
    kind = EGlobals.kInvalid
    if cursor.kind == CursorKind.CLASS_TEMPLATE :
        kind = EKind.ClassTemplate
    elif cursor.kind == CursorKind.CLASS_DECL :
        kind = EKind.Class
    else :
        kind = EKind.Struct

    node = PushNode(cursor, kind)
    node[ENode.MetaTemplateDecl] = ""
    node[ENode.Functions] = {}
    node[ENode.MemberAttributesOverride] = {}

    #Machine hooks (vkfw's networking plan, step 4e-6, section F): a struct carrying a `net_machine` member
    #declares that machine's hooks as untagged member functions -- Enter<M>_<S>, Leave<M>_<S>, Tick<M>_<S>
    #and Look<M>. Collected here, before the loop below, because a hook may be declared ahead of its machine
    #field; whether each name is a state the machine has is vkfw's content check at registration.
    machineFields = []
    for child in cursor.get_children() :
        if child.kind == CursorKind.FIELD_DECL :
            attribs = ParseComments(child, EKind.Unknown)
            machine = attribs.get("net_machine")
            if machine is not None and machine.lower() != "false" :
                machineFields.append(str(child.spelling))

    for child in cursor.get_children() :
        
        #inheritance
        if child.kind == CursorKind.CXX_BASE_SPECIFIER :
            if child.referenced :
                childFullName = GetFullName(child.referenced)
                flags = ParseComments(child.referenced, EKind.Unknown)
                if EGlobals.kInclude in flags: 
                    if str(flags[EGlobals.kInclude]) == "False" :
                        continue
                elif not childFullName in TLS().NodesToInclude :
                    continue
                AppendToStackTop({ENode.FullName: childFullName}, ENode.Parents)
            continue

        #template parameters
        if child.kind == CursorKind.TEMPLATE_TYPE_PARAMETER or child.kind == CursorKind.TEMPLATE_NON_TYPE_PARAMETER or child.kind == CursorKind.TEMPLATE_TEMPLATE_PARAMETER:
            
            kind = EGlobals.kInvalid
            if child.kind == CursorKind.TEMPLATE_TYPE_PARAMETER :
                kind = EKind.TemplateTypeParameter
            elif child.kind == CursorKind.TEMPLATE_NON_TYPE_PARAMETER :
                kind = EKind.TemplateNonTypeParameter
            elif child.kind == CursorKind.TEMPLATE_TEMPLATE_PARAMETER :
                kind = EKind.TemplateTemplateParameter

            param = PushNode(child, kind)
            PopNode()

            if child.kind == CursorKind.TEMPLATE_TYPE_PARAMETER :
                node[ENode.MetaTemplateDecl] += "typename " + param[ENode.Name] + ", "
            elif child.kind == CursorKind.TEMPLATE_NON_TYPE_PARAMETER :
                node[ENode.MetaTemplateDecl] += param[ENode.Type] + " " + param[ENode.Name] + ", "
            elif child.kind == CursorKind.TEMPLATE_TEMPLATE_PARAMETER :
                node[ENode.MetaTemplateDecl] += "template " + param[ENode.Name] + ", "

            AppendToStackTop(param, ENode.Parameters)

            continue

        flags = ParseComments(child, EKind.Unknown)

        #member variables (field)
        if child.kind == CursorKind.FIELD_DECL:
            if (EGlobals.kInclude in flags and flags[EGlobals.kInclude] == True) or isHlslDecl :
                var = ParseVar(child, False)
            continue

        if not str(child.spelling).endswith("_pyhlslgen_uniform") and not str(child.spelling).endswith("_pyhlslgen_relaxed") and not str(child.spelling).endswith("_pyhlslgen_scalar") and not str(child.spelling).endswith("_pyhlslgen") :
            if not EGlobals.kInclude in flags or flags[EGlobals.kInclude] == False :
                #An untagged method that is a machine hook of this struct's net_machine members is included
                #anyway -- the docs leave hooks untagged (networking plan, section F); every other untagged
                #declaration stays out.
                if not (child.kind == CursorKind.CXX_METHOD and machineFields and IsMachineHookName(str(child.spelling), machineFields)) :
                    continue

        #class functions
        if child.kind == CursorKind.CXX_METHOD:
            fn = ParseFunction(child, False)
            continue

        #static variables?
        if child.kind == CursorKind.VAR_DECL :
            var = ParseVar(child, False)
            continue

        #member enum definitions
        if child.kind == CursorKind.ENUM_DECL :
            #listed like any other enum: it used to go only into the struct's node, which nothing generates
            #from, so a tagged enum inside a struct was silently not reflected
            if child.is_definition() :
                ParseEnum(child, True)
            continue

        if child.kind == CursorKind.USING_DECLARATION :
            name = str(child.spelling)
            attribs = ParseComments(child)
            RefuseRenamedAttributes(f"{node.get(ENode.FullName, '?')}::{name}", attribs)
            #a function attribute is compiled into the member's info, which is the declaring type's (for_each_var
            #visits a base's members through the base), so an override here would never reach it: refused rather
            #than silently ignored
            for attrib in kFunctionAttributes :
                if attrib in attribs :
                    raise ValueError(f"pycppgen: {node.get(ENode.FullName, '?')}: {attrib}= on `using ...::{name};` is not supported; put it on {name}'s own declaration")
            if name in node[ENode.MemberAttributesOverride] :
                node[ENode.MemberAttributesOverride][name].update(attribs)
            else :
                node[ENode.MemberAttributesOverride][name] = attribs
            continue

        ParseCursor(child)

    #fixup template declaration string
    if ENode.MetaTemplateDecl in node :
        if node[ENode.MetaTemplateDecl].endswith(", ") :
            node[ENode.MetaTemplateDecl] = node[ENode.MetaTemplateDecl][:-2]

    PopNode()

    return node

#parse struct/class
def ParseHlslStruct(cursor) :
    kind = EGlobals.kInvalid
    if cursor.kind == CursorKind.CLASS_TEMPLATE or cursor.kind == CursorKind.CLASS_DECL :
        return
    kind = EKind.Struct

    node = PushNode(cursor, kind)
    node[ENode.MetaTemplateDecl] = ""
    node[ENode.Functions] = {}
    node[ENode.MemberAttributesOverride] = {}

    for child in cursor.get_children() :
        
        #inheritance
        if child.kind == CursorKind.CXX_BASE_SPECIFIER :
            if child.referenced :
                childFullName = GetFullName(child.referenced)
                ParseComments(child.referenced, EKind.Unknown)
                AppendToStackTop({ENode.FullName: childFullName}, ENode.Parents)
            continue

        #member variables (field)
        if child.kind == CursorKind.FIELD_DECL :
            ParseVar(child, False)
            continue

    PopNode()

    return node

#Parse enum definitions
def ParseEnum(cursor, isGlobal : bool = False) :

    node = PushNode(cursor, EKind.Enum)

    #underlying type
    node[ENode.UnderlyingType] = str(cursor.enum_type.spelling)

    #values
    node[ENode.EnumValues] = dict()
    for child in cursor.get_children() :
        if child.kind == CursorKind.ENUM_CONSTANT_DECL :
            node[ENode.EnumValues][child.spelling] = dict()
            node[ENode.EnumValues][child.spelling]["value"] = str(child.enum_value)
            node[ENode.EnumValues][child.spelling][ENode.Attributes] = ParseComments(child, EKind.EnumValue)

    PopNode()

    AppendToStackTop(node, ENode.Enums, isGlobal)

    if "hlsl" in node.get(ENode.Attributes, {}) :
        node[ENode.Hlsl] = True

#append to list and recurse
def ParseNamespace(cursor) :
    node = PushNode(cursor, EKind.Namespace)
    for child in cursor.get_children() :
        ParseCursor(child)
    PopNode()

    AppendToStackTop(node, ENode.Namespaces, True)

#using/typedef
def ParseTypeAlias(cursor) :
    node = PushNode(cursor, EKind.Alias)
    node[ENode.UnderlyingType] = str(cursor.underlying_typedef_type.spelling)
    PopNode()

    AppendToStackTop(node, ENode.Variables, True)

#generic parse call
def ParseCursor(cursor, forceInclude : bool = False)  -> None:
    #TODO
    if cursor.kind == CursorKind.UNION_DECL : return
    if cursor.kind == CursorKind.TYPEDEF_DECL : return
    if cursor.kind == CursorKind.PARM_DECL : return    

    fullName = GetFullName(cursor, False)
    if fullName == "" : return
    
    isHlslDeclUniform = fullName.endswith("_pyhlslgen_uniform")
    isHlslDeclRelaxed = fullName.endswith("_pyhlslgen_relaxed") or fullName.endswith("_pyhlslgen")
    isHlslDeclScalar = fullName.endswith("_pyhlslgen_scalar")
    isHlslDecl = isHlslDeclRelaxed or isHlslDeclScalar or isHlslDeclUniform
    if isHlslDecl :
        fullName = RemoveHlsl(fullName)

    #allow namespaces to be "duplicated"
    if cursor.kind != CursorKind.NAMESPACE :
        #ignore already added
        if fullName in TLS().NodeList :
            return
    
    if cursor.kind == CursorKind.NAMESPACE :
        ParseNamespace(cursor)
        return

    #ignore this kind for now
    if cursor.kind == CursorKind.TYPE_REF or cursor.kind == CursorKind.TEMPLATE_REF or cursor.kind == CursorKind.NAMESPACE_REF:
        return

    isStruct = cursor.kind == CursorKind.STRUCT_DECL or cursor.kind == CursorKind.CLASS_DECL
    isStruct |= cursor.kind == CursorKind.CLASS_TEMPLATE or cursor.kind == CursorKind.CLASS_TEMPLATE_PARTIAL_SPECIALIZATION
    isHlslDecl = isHlslDecl and isStruct

    #check if it should be parsed
    included = True
    if not forceInclude :
        flags = ParseComments(cursor, EKind.Unknown)
        if EGlobals.kInclude in flags : 
            if str(flags[EGlobals.kInclude]) == "False" :
                included = False
        elif not fullName in TLS().NodesToInclude :
            included = False

    if isStruct :
        if cursor.is_definition() and (included or isHlslDecl):
            node = ParseStruct(cursor, isHlslDecl)   
            node[ENode.Cpp] = included
            node[ENode.Hlsl] = isHlslDecl
            if isHlslDeclRelaxed:
                node[ENode.HlslLayout] = "relaxed"
            elif isHlslDeclScalar:
                node[ENode.HlslLayout] = "scalar"
            else :
                node[ENode.HlslLayout] = "uniform"
            AppendToStackTop(node, ENode.Structs)
            TLS().NodeList[fullName] = node
        return

    if not included:
        return
    
    if cursor.kind == CursorKind.ENUM_DECL :
        if cursor.is_definition() :
            ParseEnum(cursor, True)
        return

    if cursor.kind == CursorKind.VAR_DECL :
        ParseVar(cursor, True)
        return

    if cursor.kind == CursorKind.FUNCTION_DECL :
        ParseFunction(cursor, True)
        return

    if cursor.kind == CursorKind.TYPE_ALIAS_DECL :
        ParseTypeAlias(cursor)
        return

def ResolvePath(file : str) :
    return str(pathlib.Path(file).resolve())

def GetOutputFilePath(filePath : str, ext : str = "h") :
    extStart = filePath.rfind(".")
    outputPath = filePath[:extStart]
    outputPath += f".gen.{ext}"

    if ext == kHlslExtension :
        outputPath = pathlib.Path(ProjectPath).joinpath(EGlobals.kHlsliPath).joinpath(pathlib.Path(outputPath).name)

    return ResolvePath(str(outputPath))

def GetOutputFileName(filePath : str, ext  : str = "h") :
    outputPath = pathlib.Path(GetOutputFilePath(filePath, ext))
    return ResolvePath(str(outputPath.relative_to(outputPath.parent)))

def ParseTranslationUnit(tu, file) :
    global FilesToParse

    #initialize data. not NodesToInclude: ParseFile fills it from the header's pycppgen-include comments,
    #and clearing it here made pycppgen-include do nothing
    TLS().NodeList = {}
    TLS().NodeTree = {}
    TLS().NodeStack = [TLS().NodeTree]
    TLS().TokenCache = {}
    
    currentFile = str(pathlib.Path(file).resolve())
    #first = next(x for x in tu.cursor.get_children() if x.location.file and x.location.file.name in FilesToParse)
    #filteredChildren = list(filter(lambda x: x.location.file and str(pathlib.Path(x.location.file.name).resolve()) in FilesToParse, tu.cursor.get_children()))
    filteredChildren = list(filter(lambda x: x.location.file and str(pathlib.Path(x.location.file.name).resolve()) == file, tu.cursor.get_children()))
    for cursor in  filteredChildren :
        ParseCursor(cursor)

    #the cached tokens keep the translation unit alive
    TLS().TokenCache = {}

    return TLS().NodeList

#parse a header file
def ParseFile(filePath : str, options : list) :

    # Make destFilePath equal to filepath but append "__pycppgen_tmp" before the extension
    extStart = filePath.rfind(".")
    tmpPath = filePath[:extStart] + "__pycppgen_tmp" + filePath[extStart:]

    tu = None
    TLS().NodesToInclude = []

    try:
        contents = kHlslDeclarations

        #utf-8 with surrogateescape, both ways: the copy libclang parses is byte for byte the header. the
        #locale's encoding (cp1252 on Windows) failed outright on some UTF-8 text, and the generated
        #files were written in it, so a non-ASCII attribute value came out in cp1252 or failed to encode
        with open(filePath, encoding="utf-8", errors="surrogateescape") as file:
            for line in file.readlines() :
                contents += line
                m = re.match(r"\s*\/\/\s*\$\[\[pycppgen-include\s+((?>\w|\W)*)\]\]", line, flags=re.MULTILINE|re.IGNORECASE)
                if not m : continue
                for g in m.groups() :
                    TLS().NodesToInclude += g.replace(" ", ";").replace(",", ";").split(";")

        with open(tmpPath, "wt", encoding="utf-8", errors="surrogateescape") as tmpFile:
            tmpFile.write(contents)

        #-ferror-limit=0: a libclang older than the standard library the build uses (MSVC 14.51's asks for Clang 20) reports
        #errors inside it, and at the default limit of 20 the parse stopped before the header's own declarations ("tagged
        #declarations were not reflected"). _ALLOW_COMPILER_AND_STL_VERSION_MISMATCH: the STL's switch for its version check.
        args = ['-x', 'c++', '-std=c++20', "-DPYCPPGEN", "-D__clang_major__=19", "-D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH", "-ferror-limit=0",
                "-Wmacro-redefined", "-D_PYCPPGEN_=1"] + OldLibclangStubs() + options
        idx = clang.cindex.Index.create()
        tu = idx.parse(tmpPath, args = args, options = clang.cindex.TranslationUnit.PARSE_INCOMPLETE | clang.cindex.TranslationUnit.PARSE_SKIP_FUNCTION_BODIES)

        if DebugMode :
            # Print diagnostics
            for diag in tu.diagnostics:
                atomic_print(str(diag))
    except:
        #raised again: it used to be swallowed here, and the caller then failed on the missing translation
        #unit with an AttributeError that hid the actual cause
        atomic_print(f"error parsing {filePath}")
        raise
    finally:
        if os.path.exists(tmpPath):
            os.remove(tmpPath)

    return tu, tmpPath

#codegen: common type header 
def CodeGenOutputHeaderDefines(code, node) :
    
    #make a unique name
    TLS().pycppdefine = "_pycppgen_" + node[ENode.FullName].replace("::", "_").replace("<","_").replace(">","_")
    pycppdefine = TLS().pycppdefine

    lines = [
        f"//<autogen_{pycppdefine}>\n",
        f"#ifndef {pycppdefine}\n",
        f"#define {pycppdefine}\n\n"
    ]

    return code + "".join(lines)

#codegen: common type header 
def CodeGenOutputMetaHeader(code, node) :
    lines = []

    #create the specialized pycppgen struct
    #code 'template<> struct pycppgen<type_name> {
    lines.append("template<")
    if ENode.MetaTemplateDecl in node :
        lines.append(node[ENode.MetaTemplateDecl])
    lines.append(f">\nstruct pycppgen<{node[ENode.FullName]}>")
    
    if node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.ClassTemplate or node[ENode.Kind] == EKind.Struct :
        lines.append(f" : {node[ENode.FullName]}")
        if ENode.Parents in node :
            for p in node[ENode.Parents] :
                    lines.append(f", virtual pycppgen<{p}>")
    lines.extend([
        "{\n",
        f"\tusing pycppgen_t = pycppgen<{node[ENode.FullName]}>;\n",
        "\tstatic constexpr bool is_valid() { return true; }\n",
        "\tstatic constexpr const char* name() { return \"" + node[ENode.Name] + "\"; }\n",
        #fully qualified name; stable across compilers (unlike __FUNCSIG__/__PRETTY_FUNCTION__
        #derived names), so it is safe to hash into a persistable type id
        "\tstatic constexpr const char* full_name() { return \"" + node[ENode.FullName] + "\"; }\n",
        #hashed from full_name() in C++ rather than precomputed here, so there is exactly one
        #definition of the algorithm and no chance of the python and c++ sides drifting apart
        "\tstatic constexpr pycppgen_type_hash_t type_hash() { return pycppgen_hash_name(full_name()); }\n",
    ])

    code += "".join(lines)

    return code

#codegen: common type footer
def CodeGenOutputMetaFooter(code, node) :
    pycppdefine = TLS().pycppdefine

    code += "};\n\n"
    code += f"#endif //{pycppdefine}\n"

    #tag the end of autogen code
    code += f"//</autogen_{pycppdefine}>\n\n"

    pycppdefine = None

    return code

#codegen: emit attributes as array of pairs
def CodeGenOutputAttributes(node, depth : int = 0) -> str:
    if ENode.Attributes in node and len(node[ENode.Attributes]) > 0 :
        attribs = node[ENode.Attributes]

        depth += 1
        result = "{\n"

        for k, v in attribs.items() :
            if k == EGlobals.kInclude : continue
            result += "\t" * depth
            result += "{ \"" + CppStringEscape(k) + "\", "
            if len(str(v)) > 0 :
                result += "\"" + CppStringEscape(v) + "\" "
            else :
                result += "\"\" "
            result += "},\n"
        if result.endswith(",\n") : 
            result = result[:-2]
        result += "\n" 
        depth -= 1
        result += "\t" * (depth + 1) + "}"
    else :
        result = "{}"

    return result

#codegen: emit call_function definitions
def CodeGenOutputAddFunctionDeclaration(declarations, node, funcNode, isStatic : bool) :
    decl = f"static_{isStatic}_{funcNode[ENode.Type]}"
    numParams = len(funcNode[ENode.Parameters])
    #const after the parameter list, wherever it ends: "void () const noexcept" does not end with const, and its
    #call_function took a non-const object, which a const one cannot be passed as
    isConst = re.search(r"\)\s*const\b", funcNode[ENode.Type]) is not None
      
    #if call_function with the current return value and parameters doesn't exists, create it
    if not decl in declarations :
        #code 'static bool call_function(std::string view name, '
        declarations[decl] = "\tstatic bool call_function(std::string_view name, " 
        if not isStatic :
            if isConst :
                #code 'const '
                declarations[decl] += "const " 
            #code '<type>* obj, '
            declarations[decl] += node[ENode.Type] + "* obj, "

        if funcNode[ENode.ReturnType] != "void" :
            #code '<return_type>& result, '
            declarations[decl] += f"std::remove_cv_t<{funcNode[ENode.ReturnType]}>& result, "

        paramNum = 1
        for _, pv in funcNode[ENode.Parameters].items() :
            #code '_<param_num, '
            declarations[decl] += f"{pv[ENode.Type]} _{str(paramNum)}, "
            paramNum += 1

        #remove last ', ' and close parenthesis 
        declarations[decl] = declarations[decl][:-2] + ") {\n"
    
    #append name comparison + call code
    #code '     if (name == "<function_name>") {
    declarations[decl] += "\t\tif (name == \"" + funcNode[ENode.Name] + "\") {\n"
    declarations[decl] += "\t\t\t"

    if funcNode[ENode.ReturnType] != "void" :
        #code 'result = '
        declarations[decl] += "result = "

    if isStatic :   
        #code '<class_name>::<function_name>('
        declarations[decl] += f"{node[ENode.Type]}::{funcNode[ENode.Name]}("
    else :          
        #code 'obj-><function_name>('
        declarations[decl] += f"static_cast<"
        if isConst :
            #code 'const '
            declarations[decl] += "const " 
        declarations[decl] += f"pycppgen_t*>(obj)->{funcNode[ENode.Name]}("

    #code '[_1, _2...]'
    if numParams > 0 :
        paramNum = 1
        for _, pv in funcNode[ENode.Parameters].items() :
            declarations[decl] += " _" + str(paramNum) + ", "
            paramNum += 1
        declarations[decl] = declarations[decl][:-2] + ");\n"
    else :
        declarations[decl] += ");\n"

    #code '         return true;'
    #code '     }'
    declarations[decl] += "\t\t\treturn true;\n\t\t}\n"

def GenerateMemberVariableStructDefinition(node : dict, var : dict, infoName : str, isStatic : bool = False, tabs : int = 0) :
    result = ""
    
    varName = var[ENode.Name]
    fullVarName = var[ENode.FullName]

    result += "\t" * tabs + f"struct {infoName} : protected {node[ENode.Name]} " + "{\n"
    tabs += 1 
    result += "\t" * tabs + f"using {node[ENode.Name]}::{var[ENode.Name]};\n"
    result += "\t" * tabs + f"using type_t = decltype({infoName}::{varName});\n"
    result += "\t" * tabs + f"using owner_t = {node[ENode.Name]};\n"
    result += "\n"
    result += "\t" * tabs + "static constexpr const char* name() { return \"" + var[ENode.Name] + "\"; }\n"
    result += "\t" * tabs + "static constexpr const char* full_name() { return \"" + fullVarName + "\"; }\n"
    result += "\t" * tabs + "static constexpr const char* type_name() { return \"" + var[ENode.Type] + "\"; }\n"
    #std::type_info: MSVC also declares it at global scope, nothing else has to
    result += "\t" * tabs + "static const std::type_info& type_id() { return typeid(type_t); }\n"
    if isStatic :
        result += "\t" * tabs + f"static type_t* variable_ptr() " + "{ return " + f"&{infoName}::{varName}; " + "}\n"
        result += "\t" * tabs + "static constexpr size_t offset() { return 0; }\n"
    else :
        result += "\t" * tabs + f"static type_t {node[ENode.Name]}::* variable_ptr() " + "{ return " + f"&{infoName}::{varName}; " + "}\n"
        #offsetof rather than the address of a member of a null pointer: MSVC folds the latter to a
        #constant, GCC and Clang refuse it as one ("dereferencing a null pointer")
        result += "\t" * tabs + "static constexpr size_t offset() { " + f"return offsetof({infoName}, {varName}); " + "}\n"
    result += "\t" * tabs + "static constexpr size_t element_size() { return sizeof(std::remove_all_extents_t<type_t>); }\n"
    result += "\t" * tabs + "static constexpr size_t total_size() { return sizeof(type_t); }\n"
    result += "\t" * tabs + "static constexpr size_t array_rank() { return pycppgen_detail::get_rank<type_t>(); }\n"
    result += "\t" * tabs + "static constexpr auto array_extents() { return pycppgen_detail::get_extents<type_t>(); }\n"
    result += "\t" * tabs + "static constexpr bool is_const() { return std::is_const<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_array() { return std::is_array<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_pointer() { return std::is_pointer<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_integral() { return std::is_integral<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_floating_point() { return std::is_floating_point<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_enum() { return std::is_enum<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_signed() { return std::is_signed<type_t>::value; }\n"
    result += "\t" * tabs + "static constexpr bool is_unsigned() { return std::is_unsigned<type_t>::value; }\n"
    result += GenerateAttributeFunctionPointers(node, var, infoName, tabs)
    tabs -= 1
    result += "\t" * tabs + "};\n"

    return result

#the attributes that name a member function of the owning type, each given to the member's info as a function returning a
#pointer to it (`read_only=IsLocked` -> `static constexpr auto read_only_function() { return &<info>::IsLocked; }`). The info
#derives from the owner, so a protected or inherited function is named as the owner's own code would name it. The type's
#registration takes the pointer from here, which compiles one function per attribute; looking it up by name instead
#(find_function_by_name, still generated for anything else that wants it) compiles the visitor against every reflected
#function of the type, once per member, and that was most of vkfw.lib (#214).
kFunctionAttributes = ("read_only", "hidden_if", "on_edit")

#attributes renamed since they were written (old name -> new name). An annotation still using the old name fails the run,
#naming the new one, instead of being kept as an attribute nothing reads (the callback would silently never be bound).
#on_change -> on_edit: one letter from the engine's planned networking hook on_changed=, which is a different hook.
kRenamedAttributes = {"on_change" : "on_edit"}

def RefuseRenamedAttributes(where : str, attribs : dict) :
    for old, new in kRenamedAttributes.items() :
        if old in attribs :
            raise ValueError(f"pycppgen: {where}: {old}= was renamed to {new}=; rename it in the annotation")

def GenerateAttributeFunctionPointers(node : dict, var : dict, infoName : str, tabs : int) -> str :
    result = ""
    attribs = var.get(ENode.Attributes, {})
    RefuseRenamedAttributes(f"{node[ENode.FullName]}::{var[ENode.Name]}", attribs)
    for attrib in kFunctionAttributes :
        if attrib not in attribs :
            continue
        target = str(attribs[attrib]).strip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", target) is None :
            raise ValueError(f"pycppgen: {node[ENode.FullName]}::{var[ENode.Name]}: {attrib}={target!r} must name a member function of the type")
        result += "\t" * tabs + f"static constexpr auto {attrib}_function() {{ return &{infoName}::{target}; }}\n"
    return result

def GenerateMemberFunctionInfo(node, func, infoName) :
    result = ""

    funcName = func[ENode.Name]
    paramsString = func[ENode.Type][len(func[ENode.ReturnType]) + 1:]

    result += f"\t\tstruct {infoName} : protected {node[ENode.FullName]} " + "{\n"
    result += f"\t\t\tusing {node[ENode.Name]}::{func[ENode.Name]};\n"
    result += f"\t\t\tusing type_t = decltype(&{infoName}::{func[ENode.Name]});\n"
    result += f"\t\t\tusing return_type_t = {func[ENode.ReturnType]};\n"
    result += "\n"

    result += "\t\t\tstatic constexpr const char* name() { return \"" + funcName + "\"; }\n"
    result += "\t\t\tstatic constexpr const char* declaration() { return \"" + func[ENode.Type] + "\"; }\n"
    result += "\t\t\tstatic constexpr const char* return_type_name() { return \"" + func[ENode.ReturnType] + "\"; }\n"
    result += "\t\t\tstatic constexpr const char* parameters_string() { return \"" + paramsString + "\"; }\n"
    result += "\t\t\tstatic type_t function_ptr() { return &" + infoName + "::" + func[ENode.Name] + "; }\n"
    #not constexpr: attribute_map_t is not a literal type, so a constexpr function returning it is ill-formed
    #in C++20 (Clang refuses it; MSVC and GCC let it pass inside the function template)
    result += "\t\t\tstatic attribute_map_t attributes() { return " + CodeGenOutputAttributes(func, 4) + "; }\n"
    result += "\t\t\tstatic std::vector<function_parameter_info> parameters() {\n"
    result += "\t\t\t\tstd::vector<function_parameter_info> result;\n"
    for _, pv in func[ENode.Parameters].items() :
        paramInfoName = f"{pv[ENode.Name]}_info" + str(result.count('\n'))
        result += f"\t\t\t\tfunction_parameter_info {paramInfoName};\n"
        result += f"\t\t\t\t{paramInfoName}.Name = \"{pv[ENode.Name]}\";\n"
        result += f"\t\t\t\t{paramInfoName}.Type = \"{pv[ENode.Type]}\";\n"
        result += f"\t\t\t\t{paramInfoName}.DefaultValue = \"{pv[ENode.DefaultValue]}\";\n"
        result += f"\t\t\t\tresult.push_back({paramInfoName});\n"
    result += "\t\t\t\treturn result;\n"
    result += "\t\t\t}\n"

    result += "\t\t};\n"
    result += f"\t\tvisitor.template operator()<{infoName}>();\n\n"

    return result

#codegen: emit a node
def CodeGenOutputNode(node) :
   
    hppCode = cppCode = ""

    #class or structs
    if node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.ClassTemplate or node[ENode.Kind] == EKind.Struct :
        #a private member cannot be reached from the derived pycppgen<T>. most of what follows skipped it, but
        #the using-declarations, call_function and has_function did not, and the first two do not compile
        node = dict(node)
        for members in (ENode.Variables, ENode.StaticVariables, ENode.Functions, ENode.StaticFunctions) :
            if members in node :
                node[members] = { k : v for k, v in node[members].items() if v[ENode.Access] != str(AccessSpecifier.PRIVATE) }

        hppCode = CodeGenOutputHeaderDefines(hppCode, node)
        hppCode = CodeGenOutputMetaHeader(hppCode, node)

        if ENode.Variables in node :
            for _, var in node[ENode.Variables].items() :
                hppCode += f"\tusing {node[ENode.FullName]}::{var[ENode.Name]};\n"
        
        if ENode.Functions in node :
            for _, fn in node[ENode.Functions].items() :
                hppCode += f"\tusing {node[ENode.Name]}::{fn[ENode.Name]};\n"
        hppCode += "\n"

        #declare the attribute map
        hppCode += "\tstatic attribute_map_t attributes() {\n"
        hppCode += "\t\treturn " + CodeGenOutputAttributes(node, 2) + ";\n" 
        hppCode += "\t};\n\n"
        
        #variables
        if ENode.Variables in node :
            for _, var in node[ENode.Variables].items() :
                if var[ENode.Access] == str(AccessSpecifier.PROTECTED) or var[ENode.Access] == str(AccessSpecifier.PUBLIC) :
                    varName = f"{node[ENode.FullName]}::{var[ENode.Name]}"

                    hppCode += f"\t//{var[ENode.Type]} {var[ENode.Name]}\n"
                    #named through pycppgen_t, the derived class, not the owner: a protected non-static member
                    #named through its own class with no object expression is not accessible here (GCC and
                    #Clang say so, MSVC does not check), while the using-declarations above make it a member of ours
                    hppCode += f"\tusing {var[ENode.Name]}_type = decltype(pycppgen_t::{var[ENode.Name]});\n"
                    if not var[ENode.Const] :
                        hppCode += f"\tvoid set_{var[ENode.Name]}(const {var[ENode.Name]}_type& value)"
                        hppCode += "{ if constexpr (!std::is_array<" + var[ENode.Name] + "_type>::value ) { " + varName + " = value; } }\n"
                    hppCode += "\tconst auto& get_" + var[ENode.Name] + "() const { return " + varName + "; }\n"
                    hppCode += "\tauto& get_" + var[ENode.Name] + "_ref() { return " + varName + "; }\n"
                    hppCode += "\tstatic auto get_" + var[ENode.Name] + "_member_variable_info() {\n"
                    hppCode += GenerateMemberVariableStructDefinition(node, var, f"{var[ENode.Name]}_info", False, 2)           
                    hppCode += f"\t\treturn {var[ENode.Name]}_info();\n"
                    hppCode += "\t}\n\n"
        hppCode += "\n"

        #static variables
        if ENode.StaticVariables in node :
            for _, var in node[ENode.StaticVariables].items() :
                if var[ENode.Access] == str(AccessSpecifier.PROTECTED) or var[ENode.Access] == str(AccessSpecifier.PUBLIC) :
                    varName = f"{node[ENode.FullName]}::{var[ENode.Name]}"
                    hppCode += f"\t//static {var[ENode.Type]} {var[ENode.Name]}\n"
                    hppCode += f"\tusing {var[ENode.Name]}_type = decltype({varName});\n"
                    if not var[ENode.Const] :
                        hppCode += "\tconst void set_" + var[ENode.Name] + "(const " + var[ENode.Name] + "_type& value) { " + varName + " = value; }\n"
                    hppCode += "\tconst auto& get_" + var[ENode.Name] + "() const { return " + varName + "; }\n"
                    hppCode += "\tdecltype(auto) get_" + var[ENode.Name] + "_ref() { return " + varName + "; }\n"
                    hppCode += "\tstatic auto get_" + var[ENode.Name] + "_member_variable_info() {\n"
                    hppCode += GenerateMemberVariableStructDefinition(node, var, f"{var[ENode.Name]}_info", True, 2)           
                    hppCode += f"\t\treturn {var[ENode.Name]}_info();\n"
                    hppCode += "\t}\n\n"
        hppCode += "\n"

        #parent classes 
        hppCode += "\tstatic void for_each_parent(auto visitor, uint32_t maxDepth = UINT_MAX) {\n"
        if ENode.Parents in node :
            hppCode += "\t\tif(maxDepth > 0) {\n"
            for p in node[ENode.Parents] :
                typeName = "type_" + p.replace("::", "_")
                hppCode += "\t\t\tpycppgen<" + p + ">::for_each_parent(visitor, maxDepth - 1);\n"
                hppCode += f"\t\t\tvisitor.template operator()<{p}>();\n"
            hppCode += "\t\t}\n"
        hppCode += "\t};\n\n"
        
        #variable's reflection
        hppCode += "\tstatic void for_each_var(auto visitor, uint32_t maxDepth = UINT_MAX) {\n"
        if ENode.Namespace in node and node[ENode.Namespace] != "" :
            hppCode += f"\t\tusing namespace {node[ENode.Namespace]};\n"
        
        #parent variables
        if ENode.Parents in node :
            hppCode += "\t\tif(maxDepth > 0) {\n"
            for p in node[ENode.Parents] :
                hppCode += f"\t\t\tpycppgen<{p}>::for_each_var(visitor, maxDepth - 1);\n"
            hppCode += "\t\t}\n"
            hppCode += "\n"

        if ENode.Variables in node and len(node[ENode.Variables]) > 0 :
            for _, var in node[ENode.Variables].items() :
                #skip private variables
                if var[ENode.Access] == str(AccessSpecifier.PRIVATE) :
                    continue
                
                #call visitor
                hppCode += f"\t\tvisitor.template operator()<decltype(get_{var[ENode.Name]}_member_variable_info())>();\n"

        hppCode += "\t}\n\n"

        hppCode += "\tstatic void for_each_var(" + node[ENode.Type] + "* obj, auto visitor, uint32_t maxDepth = UINT_MAX) {\n"
        if ENode.Namespace in node and node[ENode.Namespace] != "" :
            hppCode += f"\t\tusing namespace {node[ENode.Namespace]};\n"
        #parent classes
        if ENode.Parents in node :
            hppCode += "\t\tif(maxDepth > 0) {\n"
            for p in node[ENode.Parents] :
                hppCode += f"\t\t\tpycppgen<{p}>::for_each_var(obj, visitor, maxDepth - 1);\n"
            hppCode += "\t\t}\n"

        if ENode.Variables in node and len(node[ENode.Variables]) > 0 :
            for _, var in node[ENode.Variables].items() :
                #skip private variables
                if var[ENode.Access] == str(AccessSpecifier.PRIVATE) :
                    continue
               
                hppCode += f"\t\tvisitor.template operator()<decltype(get_{var[ENode.Name]}_member_variable_info())>(static_cast<pycppgen_t*>(obj)->get_{var[ENode.Name]}_ref());\n"
        hppCode += "\t}\n\n"

        hppCode += "\tstatic void for_each_var(const " + node[ENode.Type] + "* obj, auto visitor, uint32_t maxDepth = UINT_MAX) {\n"
        if ENode.Namespace in node and node[ENode.Namespace] != "" :
            hppCode += f"\t\tusing namespace {node[ENode.Namespace]};\n"
        #parent classes
        if ENode.Parents in node :
            hppCode += "\t\tif(maxDepth > 0) {\n"
            for p in node[ENode.Parents] :
                hppCode += f"\t\t\tpycppgen<{p}>::for_each_var(obj, visitor, maxDepth - 1);\n"
            hppCode += "\t\t}\n"

        if ENode.Variables in node and len(node[ENode.Variables]) > 0 :
            for _, var in node[ENode.Variables].items() :
                #skip private variables
                if var[ENode.Access] == str(AccessSpecifier.PRIVATE) :
                    continue

                #call visitor
                hppCode += f"\t\tvisitor.template operator()<decltype(get_{var[ENode.Name]}_member_variable_info())>(static_cast<const pycppgen_t*>(obj)->get_{var[ENode.Name]}());\n"
        hppCode += "\t}\n\n"

        #do the same for static variables
        hppCode += "\tstatic void for_each_static_var(auto visitor) {\n"
        if ENode.StaticVariables in node and len(node[ENode.StaticVariables]) > 0 :
            for _, var in node[ENode.StaticVariables].items() :
                #skip private variables
                if var[ENode.Access] == str(AccessSpecifier.PRIVATE) :
                    continue
               
                #call visitor
                hppCode += f"\t\tvisitor.template operator()<decltype(get_{var[ENode.Name]}_member_variable_info())>();\n"
        hppCode += "\t}\n\n"
        
        #get_var_attributes
        hppCode += "\tstatic attribute_map_t get_var_attributes(std::string_view name) {\n"
        if ENode.Namespace in node and node[ENode.Namespace] != "" :
            hppCode += f"\t\tusing namespace {node[ENode.Namespace]};\n"
        
        hppCode += f"\t\tattribute_map_t result;\n"

        if ENode.Variables in node and len(node[ENode.Variables]) > 0 :
            for _, var in node[ENode.Variables].items() :
                #skip private variables
                if var[ENode.Access] == str(AccessSpecifier.PRIVATE) :
                    continue
                
                hppCode += f"\t\tif (name == \"{var[ENode.Name]}\")\n"
                hppCode += f"\t\t\t result = {CodeGenOutputAttributes(var, 3)};\n"
            
        #parent classes
        if ENode.Parents in node :
            hppCode += "\n"
            for p in node[ENode.Parents] :
                hppCode += "\t\tif (result.empty())\n"
                hppCode += f"\t\t\tresult = pycppgen<{p}>::get_var_attributes(name);\n"
            hppCode += "\n"

        if ENode.MemberAttributesOverride in node and len(node[ENode.MemberAttributesOverride]) > 0:
            hppCode += f"\t\t//overrides\n"
            overrides = node[ENode.MemberAttributesOverride]
            for o in overrides :
                hppCode += f"\t\tif (name == \"{o}\")\n"
                hppCode += "\t\t{\n"
                for r in overrides[o]:
                    #the internal include flag is not an attribute: every other attribute list skips it, and
                    #here it came out as result["include"] = "True"
                    if r == EGlobals.kInclude :
                        continue
                    hppCode += f"\t\t\tresult[\"{CppStringEscape(r)}\"] = \"{CppStringEscape(overrides[o][r])}\";\n"
                hppCode += "\t\t}\n"

        hppCode += "\t\treturn result;\n"
        hppCode += "\t}\n\n"

        #serialization creates a dump (output) and parse (input) functions
        hppCode += "\ttemplate<typename T> static bool dump(T& result, const " + node[ENode.Type] + "* obj) {\n"
        if ENode.Parents in node :
            for parent in node[ENode.Parents] :
                hppCode += f"\t\tpycppgen<{parent}>::dump(result, obj);\n"

        if ENode.Variables in node and len(node[ENode.Variables]) > 0 :
            #serialize the values
            for _, var in node[ENode.Variables].items() :
                if EGlobals.kSerialize in var[ENode.Attributes] and (var[ENode.Access] == str(AccessSpecifier.PUBLIC) or var[ENode.Access] == str(AccessSpecifier.PROTECTED)) :
                    hppCode += f"\t\tresult[\"{var[ENode.Name]}\"] = static_cast<const pycppgen_t*>(obj)->get_{var[ENode.Name]}();\n"
        hppCode += "\t\treturn true;\n"
        hppCode += "\t}\n\n"

        hppCode += "\ttemplate<typename T, typename R> static bool parse(const T& data, R* obj) {\n"
        if ENode.Parents in node :
            for parent in node[ENode.Parents] :
                #as the parent type: the parent's parse casts obj to its own pycppgen<>, which a pointer to
                #the derived type is not related to, so a derived type's parse did not compile
                hppCode += f"\t\tpycppgen<{parent}>::parse(data, static_cast<{parent}*>(obj));\n"
        if ENode.Variables in node and len(node[ENode.Variables]) > 0 :
            for _, var in node[ENode.Variables].items() :
                if EGlobals.kSerialize in var[ENode.Attributes] and (var[ENode.Access] == str(AccessSpecifier.PUBLIC) or var[ENode.Access] == str(AccessSpecifier.PROTECTED)) :
                    hppCode += "\t\tif (data.contains(\"" + var[ENode.Name]+ "\"))\n"
                    hppCode += "\t\t\tstatic_cast<pycppgen_t*>(obj)->set_" + var[ENode.Name] + "(data[\"" + var[ENode.Name]+ "\"]);\n"
        hppCode += "\t\treturn true;\n"
        hppCode += "\t}\n\n"

        #functions
        hppCode += "\tstatic void for_each_function(auto visitor, uint32_t maxDepth = UINT_MAX) {\n"
        if ENode.Namespace in node and node[ENode.Namespace] != "" :
            hppCode += f"\t\tusing namespace {node[ENode.Namespace]};\n"

        if ENode.Parents in node :
            hppCode += "\t\tif(maxDepth > 0) {\n"
            for p in node[ENode.Parents] :
                hppCode += f"\t\t\tpycppgen<{p}>::for_each_function(visitor, maxDepth - 1);\n"
            hppCode += "\t\t}\n"

        if ENode.Functions in node and len(node[ENode.Functions]) > 0 :
            for _, func in node[ENode.Functions].items() :
                if func[ENode.Access] == str(AccessSpecifier.PUBLIC) or func[ENode.Access] == str(AccessSpecifier.PROTECTED) :
                    funcName = func[ENode.Name]
                    infoName = f"{funcName}_info_" + str(hppCode.count('\n'))

                    hppCode += GenerateMemberFunctionInfo(node, func, infoName)
        hppCode += "\t}\n\n"

        #functions
        hppCode += "\tstatic bool find_function_by_name(std::string_view name, auto visitor, uint32_t maxDepth = UINT_MAX) {\n"
        hppCode += "\t\tbool result = false;\n"
        hppCode += "\t\tfor_each_function([&]<typename R>() {\n"
        hppCode += "\t\t\tif (R::name() == name) { result = true; visitor.template operator()<R>(); } \n"
        hppCode += "\t\t}, maxDepth);\n"
        hppCode += "\treturn result;\n"
        hppCode += "\t}\n\n"
        
        #has_function by name declaration
        hppCode += "\tstatic constexpr bool has_function(std::string_view name, uint32_t maxDepth = UINT_MAX) {\n"
        if ENode.Namespace in node and node[ENode.Namespace] != "" :
            hppCode += f"\t\tusing namespace {node[ENode.Namespace]};\n"

        if ENode.Functions in node :
            for _, v in node[ENode.Functions].items() :
                hppCode += f"\t\tif (name == std::string_view(\"{v[ENode.Name]}\")) return true; \n"
        if ENode.StaticFunctions in node :
            for _, v in node[ENode.StaticFunctions].items() :
                hppCode += f"\t\tif (name == std::string_view(\"{v[ENode.Name]}\")) return true; \n"
        if ENode.Parents in node :
            hppCode += "\t\tif(maxDepth > 0) {\n"
            for p in node[ENode.Parents] :
                hppCode += f"\t\t\tif (pycppgen<{p}>::has_function(name, maxDepth)) return true;\n"
            hppCode += "\t\t}\n"
        hppCode += "\t\treturn false;\n\t}\n\n"

        declarations = dict()

        #append functions
        if ENode.Functions in node :
            for _, v in node[ENode.Functions].items() :
                CodeGenOutputAddFunctionDeclaration(declarations, node, v, False)

        #append static functions
        if ENode.StaticFunctions in node and len(node[ENode.StaticFunctions]) > 0 :
            for _, v in node[ENode.StaticFunctions].items() :
                CodeGenOutputAddFunctionDeclaration(declarations, node, v, True)

        for _, v in declarations.items() :
            hppCode += v + "\t\treturn false;\n\t}\n\n"

        hppCode = CodeGenOutputMetaFooter(hppCode, node)

    elif node[ENode.Kind] == EKind.Enum :
        hppCode = CodeGenOutputHeaderDefines(hppCode, node)
        hppCode = CodeGenOutputMetaHeader(hppCode, node)

        #append enum attributes. static, as a type's are: an enum's could only be read through an instance
        hppCode += "\tstatic attribute_map_t attributes() {\n"
        hppCode += "\t\treturn " + CodeGenOutputAttributes(node, 2) + ";\n" 
        hppCode += "};\n\n"

        if ENode.EnumValues in node :
            #for each enum
            hppCode += "\ttemplate<typename FN> static void for_each_enum_value(FN&& visitor) {\n"
            for k, v in node[ENode.EnumValues].items() :
                hppCode += "\t\tvisitor( " + node[ENode.FullName] + "::" + k + " );\n"
            hppCode += "\t}\n"

            #enum to string
            hppCode += "\tstatic constexpr std::string_view enum_to_string(" + node[ENode.FullName] + " value) {\n"
            for k, v in node[ENode.EnumValues].items() :
                hppCode += "\t\tif (value == " + node[ENode.FullName] + "::" + k + " ) return \"" + k + "\";\n"
            hppCode += "\t\treturn \"\";\n"
            hppCode += "\t}\n"

            hppCode += "\tstatic std::string bitfield_to_string(" + node[ENode.FullName] + " value) {\n"
            hppCode += f"\t\tusing type = std::underlying_type_t<{node[ENode.FullName]}>;\n"
            hppCode += f"\t\tstd::string result;\n"
            for k, v in node[ENode.EnumValues].items() :
                hppCode += f"\t\tif ((type)value & (type){node[ENode.FullName]}::{k}) result += \"|{k}\";\n"
            hppCode += "\t\treturn result.empty() ? result : std::string{result.begin() + 1, result.end()};\n"
            hppCode += "\t}\n"

            #string to enum
            hppCode += "\tstatic constexpr " + node[ENode.FullName] + " string_to_enum(std::string_view value) {\n"
            for k, v in node[ENode.EnumValues].items() :
                hppCode += "\t\tif (value == \"" + k + "\") return " + node[ENode.FullName] + "::" + k + ";\n"
            hppCode += "\t\treturn static_cast<" + node[ENode.FullName] + ">(-1);\n"
            hppCode += "\t}\n"

            hppCode += "\tstatic " + node[ENode.FullName] + " string_to_bitfield(std::string_view value) {\n"
            hppCode += f"\t\tusing type = std::underlying_type_t<{node[ENode.FullName]}>;\n"
            hppCode += f"\t\tstd::string str(value);\n"
            hppCode += f"\t\tstr.erase(std::remove(str.begin(), str.end(), ' '), str.end());\n"
            hppCode += f"\t\tconst std::vector<std::string> tokens = pycppgen_detail::split_string(str, '|');\n"
            hppCode += f"\t\ttype result = 0;\n"
            for k, v in node[ENode.EnumValues].items() :
                hppCode += f"\t\tif (std::ranges::find(tokens, \"{k}\") != tokens.end()) result |= (type){node[ENode.FullName]}::{k};\n"
            hppCode += f"\t\treturn ({node[ENode.FullName]}) result;\n"
            hppCode += "\t}\n"

            #enum value attributes
            hppCode += "\tstatic attribute_map_t enum_value_attributes(" + node[ENode.FullName] + " value) {\n"
            for k, v in node[ENode.EnumValues].items() :
                hppCode += "\t\tif (value == " + node[ENode.FullName] + "::" + k + ") {\n\t\t\treturn " + CodeGenOutputAttributes(v, 3) + ";\n\t\t}\n"
            hppCode += "\t\treturn {};\n"
            hppCode += "\t}\n"

        hppCode = CodeGenOutputMetaFooter(hppCode, node)

        # "flags" is the spelling to use; "bitmask" is kept so existing annotations keep working.
        attributes = node.get(ENode.Attributes, {})
        if "flags" in attributes or "bitmask" in attributes :
            T = node[ENode.FullName]
            U = f"std::underlying_type_t<{T}>"

            # | and & yield pycppgen_flags_result rather than the enum, so the result converts to
            # bool as well as back to the enum -- `if (a & Mask)` does not compile otherwise, since
            # a scoped enum has no bool conversion. Everything else returns the enum directly.
            hppCode += f"constexpr inline pycppgen_flags_result<{T}> operator|({T} a, {T} b) {{ return static_cast<{T}>(static_cast<{U}>(a) | static_cast<{U}>(b)); }}\n"
            hppCode += f"constexpr inline pycppgen_flags_result<{T}> operator&({T} a, {T} b) {{ return static_cast<{T}>(static_cast<{U}>(a) & static_cast<{U}>(b)); }}\n"
            hppCode += f"constexpr inline pycppgen_flags_result<{T}> operator^({T} a, {T} b) {{ return static_cast<{T}>(static_cast<{U}>(a) ^ static_cast<{U}>(b)); }}\n"
            hppCode += f"constexpr inline {T} operator~({T} a) {{ return static_cast<{T}>(~static_cast<{U}>(a)); }}\n"
            hppCode += f"constexpr inline {T}& operator|=({T}& a, {T} b) {{ a = static_cast<{T}>(static_cast<{U}>(a) | static_cast<{U}>(b)); return a; }}\n"
            hppCode += f"constexpr inline {T}& operator&=({T}& a, {T} b) {{ a = static_cast<{T}>(static_cast<{U}>(a) & static_cast<{U}>(b)); return a; }}\n"
            hppCode += f"constexpr inline {T}& operator^=({T}& a, {T} b) {{ a = static_cast<{T}>(static_cast<{U}>(a) ^ static_cast<{U}>(b)); return a; }}\n"

    return hppCode, cppCode

#codegen: output file
def CodeGen(filePath : str) :

    #clear data
    TLS().NodesToInclude = []
    TLS().NodeTree = {}
    TLS().NodeStack = [TLS().NodeTree]   

    TLS().NodeList = PerFileData[filePath]["NodeList"]

    cppCode = ""
    hlslCode = ""
    hppCode = "#pragma once\n\n"
    hppCode += "#include \"pycppgen.h\"\n"

    parentPath = pathlib.Path(filePath).parent
    if "IncludedFiles" in PerFileData[filePath] :
        for f in sorted(PerFileData[filePath]["IncludedFiles"]) :
            if f in PerFileData and "NodeList" in PerFileData[f] :
                hppCode += f"#include \"{pathlib.Path(GetOutputFilePath(f)).relative_to(ProjectPath, walk_up=True)}\"\n"

    hppCode += "#include \"" + str(pathlib.Path(filePath).relative_to(ProjectPath, walk_up=True)) + "\"\n\n"

    for key in TLS().NodeList :
        node = TLS().NodeList[key]
        if ENode.Cpp in node and node[ENode.Cpp] :
            newHppCode, newCppCode = CodeGenOutputNode(node)
            hppCode += newHppCode
            cppCode += newCppCode

    # Collect all HLSL nodes and process them in dependency order so nested
    # user-struct members are always generated before the structs that use them.
    hlslNodes = [(key, TLS().NodeList[key]) for key in TLS().NodeList
                 if ENode.Hlsl in TLS().NodeList[key] and TLS().NodeList[key][ENode.Hlsl]
                 and TLS().NodeList[key][ENode.Kind] != EKind.Enum]

    generatedStructs = {}   # name -> (hlsl_definition_block, total_size_bytes)
    pending = list(hlslNodes)

    while pending :
        progress = False
        nextPending = []
        for key, node in pending :
            # Check whether all user-struct member types are already resolved
            allResolved = True
            if ENode.Variables in node :
                for _, var in node[ENode.Variables].items() :
                    size, baseType, _, _, _ = PreParseHlsl(var[ENode.Type], node[ENode.HlslLayout], generatedStructs)
                    if size == 0 :
                        # size==0 means truly unknown type (not a user struct in generatedStructs)
                        # Check if it's a potential user struct that just hasn't been generated yet
                        userMatch = re.fullmatch(r'(\w+)\s*(?:\[(\w+)\])?', var[ENode.Type])
                        if userMatch :
                            baseName = RemoveHlsl(userMatch.group(1))
                            # If this name is a known HLSL node that is still pending, defer
                            if any(n[ENode.Name] == baseName for _, n in pending if (_, n) != (key, node)) :
                                allResolved = False
                                break
            if allResolved :
                hlslCode = CodeGenHlslNode(hlslCode, node, generatedStructs)
                progress = True
            else :
                nextPending.append((key, node))
        if not progress :
            # No progress possible — cycle or missing dep; process remaining as-is
            for key, node in nextPending :
                hlslCode = CodeGenHlslNode(hlslCode, node, generatedStructs)
            break
        pending = nextPending

    hlslEnumNodes = [(k, v) for k, v in TLS().NodeList.items()
                     if v[ENode.Kind] == EKind.Enum and v.get(ENode.Hlsl, False)]
    for _, node in hlslEnumNodes :
        hlslCode = CodeGenHlslEnumNode(hlslCode, node)

    hppCode += "namespace pycppgen_globals {\n"
    for _, func in TLS().NodeList.items() :
        if func[ENode.Kind] == EKind.FreeFunction :
            hppCode += "//" + func[ENode.FullName] + "\n"

    for _, var in TLS().NodeList.items() :
        if var[ENode.Kind] == EKind.FreeVariable :
            hppCode += "//" + var[ENode.Type] + " " + var[ENode.FullName] + "\n"

    hppCode += "}\n"

    hppFile = GetOutputFilePath(filePath, "h")
    cppFile = GetOutputFilePath(filePath, "cpp")
    hlslFile = GetOutputFilePath(filePath, kHlslExtension)
    
    write_file_if_different(hppFile, hppCode if hppCode != "" else None)
    write_file_if_different(cppFile, f"#include \"{hppFile}\"\n\n{cppCode}" if cppCode != "" else None)
    if hlslCode != "" :
        write_file_if_different(hlslFile, get_final_hlsl_conent(hlslCode, hlslFile))
    elif not HlslOwners.get(hlslFile) :
        #no other header writes a file of that name: this one's is stale
        write_file_if_different(hlslFile, None)

#codegen: emit for each type call
def CodeGenGlobalAddForEachTypeCall(code, node) :
    if node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct : #or node[ENode.Kind] == EKind.ClassTemplate:
        code += f"\t\tvisitor.template operator()<{node[ENode.FullName]}>();\n"
    return code

#whether a cached file belongs to the project being generated rather than to a --P dependency whose
#cache was merged in. keys are absolute header paths; the merged-list key ("pycppgen.gen.h") is not.
def IsModuleFile(file) :
    path = pathlib.Path(file)
    return path.is_absolute() and path.is_relative_to(ProjectPath)

#only direct bases are parsed (ParseStruct/CXX_BASE_SPECIFIER), so walk them to get the full
#ancestor set. unreflected bases are already dropped at parse time and simply end the chain.
def CollectAllParents(fullName, result = None) :
    if result is None :
        result = []
    node = TLS().NodeList.get(fullName)
    if node is None or not ENode.Parents in node :
        return result
    for p in node[ENode.Parents] :
        if p not in result : #also guards against a malformed cache looping forever
            result.append(p)
            CollectAllParents(p, result)
    return result

#codegen: output global file
def CodeGenGlobalHeader(path : str) :
    
    code = """
#pragma once

#ifndef _PYCPPGEN_HEADER_
#define _PYCPPGEN_HEADER_

#include <climits>
#include <cstddef>
#include <cstdint>
#include <typeinfo>
#include <string>
#include <string_view>
#include <array>
#include <vector>
#include <map>
#include <unordered_map>
#include <functional>
#include <type_traits>
#include <algorithm>
#include <sstream>
#include <any>

using attribute_map_t = std::unordered_map<std::string_view, std::string_view>;

// uint64_t rather than size_t: the FNV constants below are 64 bit, so a 32 bit size_t would
// silently truncate them and yield different values on a 32 bit target.
using pycppgen_type_hash_t = uint64_t;

// FNV-1a (64 bit) over the fully qualified type name. Unlike typeid().hash_code(), which varies
// between builds and processes, this is stable everywhere the name is, so it is safe to persist
// to disk and to use as a cross-process type id.
constexpr pycppgen_type_hash_t pycppgen_hash_name(std::string_view name)
{
	pycppgen_type_hash_t hash = 14695981039346656037ull;
	for (const char c : name)
	{
		hash ^= static_cast<pycppgen_type_hash_t>(static_cast<unsigned char>(c));
		hash *= 1099511628211ull;
	}
	return hash;
}

// Result of | and & on a flags enum.
//
// Returning the enum itself would be enough to combine values, but not to test them: a scoped
// enum has no conversion to bool, so `if (flags & Mask)` does not compile. Converting to either
// bool or the enum makes both `if (a & b)` and `E c = a | b;` work, which is the whole point of a
// flags enum. Named rather than anonymous so it can appear in a header without surprising anyone.
template<typename E>
struct pycppgen_flags_result
{
	E Value;

	constexpr pycppgen_flags_result(E value) : Value(value) {}
	constexpr operator E() const { return Value; }
	constexpr operator bool() const { return static_cast<std::underlying_type_t<E>>(Value) != 0; }

	constexpr bool operator==(const pycppgen_flags_result& other) const = default;
	constexpr bool operator==(E other) const { return Value == other; }
};

struct function_parameter_info {
	std::string_view Name;
	std::string_view Type;
	std::string_view DefaultValue;
};

""" + kPyhlslgenHeader + """

template<typename T = void> struct pycppgen { static constexpr bool is_valid() { return false; } };
template<> struct pycppgen<void> 
{
    inline pycppgen(std::string_view name);
    inline pycppgen(const std::type_info& info) : HashCode(info.hash_code()) {}
    inline const char* name() const;
    inline attribute_map_t get_var_attributes(std::string_view name) const;
    inline void for_each_var(auto visitor, uint32_t maxDepth = UINT_MAX) const;
    template<typename T> static void for_each_var(const T* obj, auto visitor, uint32_t maxDepth = UINT_MAX);
    template<typename T> static void for_each_var(T* obj, auto visitor, uint32_t maxDepth = UINT_MAX);   
    template<typename T, typename R> static bool dump(T& result, const R* obj); 
    template<typename T, typename R> static bool parse(const T& data, R* obj); 

protected:
    decltype(std::declval<std::type_info>().hash_code()) HashCode = 0;
};

template<typename T> requires (!std::is_pointer_v<T>)
auto pycppgen_of(const T&) 
{
	return pycppgen<std::decay_t<T>>(); 
}

// The reflection of what a pointer points at. A type that nothing can derive from -- one that is not
// polymorphic, or is final -- has its static type for its dynamic type, so it is reflected directly.
// Anything else can point at a more derived object, and is dispatched on typeid at run time.
//
// The distinction is not only an optimisation. pycppgen<void> has a branch for every reflected type, and
// a visitor passed to its for_each_var is instantiated for all of them; one that instantiates more
// reflected code in turn (a property drawer, a serializer) multiplies that across every type it is
// used on, which compiled to minutes per translation unit. A type that is reflected statically
// instantiates the visitor once.
template<typename T> requires (std::is_pointer_v<T>)
auto pycppgen_of(const T t) 
{
	using object_t = std::remove_cv_t<std::remove_pointer_t<T>>;
	if constexpr (pycppgen<object_t>::is_valid() && (!std::is_polymorphic_v<object_t> || std::is_final_v<object_t>))
		return pycppgen<object_t>();
	else
		return pycppgen<void>(typeid(*t));
}

namespace pycppgen_detail
{
	template <typename T> constexpr size_t get_rank() { return std::rank_v<T>; }
	template <typename T> constexpr std::vector<size_t> get_extents() { return {}; }

	template <typename T> constexpr std::vector<size_t> get_extents(const T& arr) { return {}; }
	template <typename T, std::size_t N> constexpr std::vector<size_t> get_extents(const std::array<T, N>& arr) { return { N }; }
	template <typename T, std::size_t N> constexpr std::vector<size_t> get_extents(T (&)[N]) { return { N }; }
	
	template <typename T, std::size_t N, std::size_t M, typename... Dims>
	constexpr std::vector<std::size_t> get_extents(T (&)[N][M], Dims... dims) {
	    std::vector<size_t> extents = {N, M};
	    (extents.push_back(dims), ...);
	    return extents;
	}

	template <typename T, std::size_t N, std::size_t M, std::size_t B, typename... Dims>
	constexpr std::vector<std::size_t> get_extents(T (&)[N][M][B], Dims... dims) {
	    std::vector<size_t> extents = {N, M, B};
	    (extents.push_back(dims), ...);
	    return extents;
	}

    inline std::vector<std::string> split_string(const std::string_view str, char delimiter) {
        std::vector<std::string> tokens;
        std::string token;
        std::istringstream tokenStream(std::string{str});
        while (std::getline(tokenStream, token, delimiter)) {
            tokens.push_back(token);
        }
        return tokens;
    }
}

#endif //_PYCPPGEN_HEADER_
    """

    #rewritten only when it changes: every reflected header includes it, and writing it on every global
    #step recompiled the whole project each time a reflected type was added, removed or renamed
    headerPath = os.path.join(path, "pycppgen.h")
    if not IsFileDifferent(headerPath, code) :
        return []
    write_file_if_different(headerPath, code, touch=False)
    return [headerPath]

#writes pycppgen.h and pycppgen.gen.h where their text changed and returns the ones it wrote
def CodeGenGlobal(path : str) -> list :
    global PerFileData

    written = CodeGenGlobalHeader(path)

    #pycppgen.gen.h
    code = ""
    code += "#pragma once\n\n"
    code += "\n"
    code += "#include \"pycppgen.h\"\n"
    for k in sorted(PerFileData) :
        if not k.endswith(".gen.h") :
            relPath = pathlib.Path(GetOutputFilePath(k)).relative_to(ProjectPath, walk_up=True)
            relPath = str(relPath).replace('\\', '/')
            code += f"#include \"{relPath}\"\n"

    code += "\nnamespace pycppgen_globals\n{\n"

    code += "\tstatic void for_each_type(auto visitor) {\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp]:
            code = CodeGenGlobalAddForEachTypeCall(code, node)
    code += "\t}\n\n"

    #the same, restricted to the types this project defines itself. for_each_type also lists every
    #type merged in from the --P dependencies, so per-type work driven by it (registration, say) is
    #redone by every dependent; driven by this, each module does its own types once, in its own build.
    moduleTypes = set()
    for file, data in PerFileData.items() :
        if "NodeList" in data and IsModuleFile(file) :
            moduleTypes.update(data["NodeList"].keys())

    code += "\tstatic void for_each_module_type(auto visitor) {\n"
    for name, node in TLS().NodeList.items() :
        if name in moduleTypes and ENode.Cpp in node and node[ENode.Cpp]:
            code = CodeGenGlobalAddForEachTypeCall(code, node)
    code += "\t}\n\n"

    #the same list cut into Parts consecutive slices, Part the one visited, so that a project can register its types from several
    #files compiled in parallel (vkfw's build/CMakeLists.txt, add_vkfw_type_registration) instead of one that instantiates every
    #type's registration by itself at the end of a build. Visiting parts 0..Parts-1 in turn is for_each_module_type, in its order.
    #Each slice is a discarded if-constexpr branch outside its part, so a part instantiates its own types only.
    #The slices are even in an estimate of the cost, not in count: a type's registration walks its reflected variables and its
    #ancestors' (an entity's are SEntity's too), so its weight is 1 + those variables. Measured on vkfw (137 types, each compiled
    #alone): an even count put the 17 entity types in one slice of 8, the slowest by far; this weight comes within 40% of a split
    #by the measured costs themselves, which a generator cannot know.
    moduleTypes_ = [node for name, node in TLS().NodeList.items()
                    if name in moduleTypes and ENode.Cpp in node and node[ENode.Cpp]
                    and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct)]
    def RegistrationWeight(node) :
        weight = 1
        for owner in [node[ENode.FullName]] + CollectAllParents(node[ENode.FullName]) :
            ownerNode = TLS().NodeList.get(owner)
            if ownerNode is not None and ENode.Variables in ownerNode :
                weight += sum(1 for var in ownerNode[ENode.Variables].values()
                              if var[ENode.Access] == str(AccessSpecifier.PROTECTED) or var[ENode.Access] == str(AccessSpecifier.PUBLIC))
        return weight
    weights = [RegistrationWeight(node) for node in moduleTypes_]
    totalWeight = max(sum(weights), 1)
    code += "\ttemplate<int Part, int Parts>\n"
    code += "\tstatic void for_each_module_type_part(auto visitor) {\n"
    code += "\t\tstatic_assert(Parts > 0 && Part >= 0 && Part < Parts);\n"
    before = 0
    for node, weight in zip(moduleTypes_, weights) :
        #the weight of the types ahead of it, of all of them: which slice it starts in
        code += f"\t\tif constexpr ({before}ull * Parts / {totalWeight} == Part) visitor.template operator()<{node[ENode.FullName]}>();\n"
        before += weight
    code += "\t}\n\n"

    #type_hash -> transitive ancestor hashes. keyed by pycppgen_hash_name(full_name()) so the table
    #can be queried from a hash read back off disk, which typeid()-based ids cannot support.
    code += "\tinline const std::map<pycppgen_type_hash_t, std::vector<pycppgen_type_hash_t>>& type_ancestors()\n"
    code += "\t{\n"
    code += "\t\tstatic const std::map<pycppgen_type_hash_t, std::vector<pycppgen_type_hash_t>> table = {\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            parents = CollectAllParents(node[ENode.FullName])
            entries = ", ".join([f"pycppgen<{p}>::type_hash()" for p in parents])
            code += "\t\t\t{ pycppgen<" + node[ENode.FullName] + ">::type_hash(), { " + entries + " } },\n"
    code += "\t\t};\n"
    code += "\t\treturn table;\n"
    code += "\t}\n\n"

    code += "\tinline bool is_child_of(pycppgen_type_hash_t base, pycppgen_type_hash_t derived)\n"
    code += "\t{\n"
    code += "\t\tif (base == derived) return true;\n"
    code += "\t\tconst auto& table = type_ancestors();\n"
    code += "\t\tconst auto it = table.find(derived);\n"
    code += "\t\tif (it == table.end()) return false;\n"
    code += "\t\treturn std::find(it->second.begin(), it->second.end(), base) != it->second.end();\n"
    code += "\t}\n\n"

    #reverse lookup for diagnostics: a hash off disk has no name attached to it otherwise
    code += "\tinline std::string_view type_name_from_hash(pycppgen_type_hash_t hash)\n"
    code += "\t{\n"
    code += "\t\tstatic const std::map<pycppgen_type_hash_t, std::string_view> table = {\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            code += "\t\t\t{ pycppgen<" + node[ENode.FullName] + ">::type_hash(), \"" + node[ENode.FullName] + "\" },\n"
    code += "\t\t};\n"
    code += "\t\tconst auto it = table.find(hash);\n"
    code += "\t\treturn it != table.end() ? it->second : std::string_view{};\n"
    code += "\t}\n\n"

    code += "\tstatic void for_each_enum(auto visitor)\n"
    code += "\t{\n"
    for _, node in TLS().NodeList.items() :
        if node[ENode.Kind] == EKind.Enum :
            code += f"\t\tvisitor.template operator()<{node[ENode.FullName]}>();\n"
    code += "\t}\n\n"

    code += "\tstatic void for_each_type_call_static_by_name(std::string_view funcName) {\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) and ENode.StaticFunctions in node :
            for _, func in node[ENode.StaticFunctions].items() :
                if func[ENode.Access] == str(AccessSpecifier.PRIVATE) :
                    continue
                if (not ENode.Parameters in func or len(func[ENode.Parameters]) == 0) and (not ENode.ReturnType in func or func[ENode.ReturnType] == "void"):
                    #once per type: call_function dispatches on the name itself, so a line per static void()
                    #function called the matching one as many times as the type had such functions
                    code += f"\t\tpycppgen<{node[ENode.FullName]}>::call_function(funcName);\n"
                    break
    code += "\t}\n"
    code += "}\n\n"

    # The dispatches below are flat `if (...) return` lines, not an else-if chain: every `else if` is one more level of
    # nesting to MSVC, which stops at 128 (C1061) -- a module with that many types failed to compile.
    code += "const char* pycppgen<void>::name() const\n"
    code += "{\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            code += f"\tif (HashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::name();\n"
    code += "\treturn \"\";\n"
    code += "}\n\n"

    # The dispatch to the dynamic type is not a level of the hierarchy, so maxDepth passes through unchanged. It used
    # to be decremented: 0 wrapped to UINT_MAX (every ancestor), and any other depth reached one level less than
    # pycppgen<T> called directly, which is what pycppgen_of does for a type nothing can derive from.
    code += "template<typename T> void pycppgen<void>::for_each_var(const T* obj, auto visitor, uint32_t maxDepth)\n"
    code += "{\n"
    code += f"\tconst auto hashCode = obj ? typeid(*obj).hash_code() : 0;\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            code += f"\tif (hashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::for_each_var((const {node[ENode.FullName]}*)obj, visitor, maxDepth);\n"
    code += "}\n\n"

    code += "template<typename T> void pycppgen<void>::for_each_var(T* obj, auto visitor, uint32_t maxDepth)\n"
    code += "{\n"
    code += f"\tconst auto hashCode = obj ? typeid(*obj).hash_code() : 0;\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            code += f"\tif (hashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::for_each_var(({node[ENode.FullName]}*)obj, visitor, maxDepth);\n"
    code += "}\n\n"

    code += "template<typename T, typename R> bool pycppgen<void>::dump(T& result, const R* obj)\n"
    code += "{\n"
    code += f"\tconst auto hashCode = obj ? typeid(*obj).hash_code() : 0;\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) and EGlobals.kSerialize in node[ENode.Attributes] :
            code += f"\tif (hashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::dump(result, (const {node[ENode.FullName]}*)obj);\n"
    code += "\treturn false;\n"
    code += "}\n\n"

    code += "template<typename T, typename R> bool pycppgen<void>::parse(const T& data, R* obj)\n"
    code += "{\n"
    code += f"\tconst auto hashCode = obj ? typeid(*obj).hash_code() : 0;\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) and EGlobals.kSerialize in node[ENode.Attributes] :
            code += f"\tif (hashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            #not const: parse writes through it, and given a const pointer the per-type parse does not compile
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::parse(data, ({node[ENode.FullName]}*)obj);\n"
    code += "\treturn false;\n"
    code += "}\n\n"


    # Every full name first, then the short names: a type matched on its short name used to hide a later type whose
    # full name is exactly that (ns::Foo before ::Foo made "Foo" ns::Foo). A name nothing matches leaves HashCode 0.
    code += "inline pycppgen<void>::pycppgen(std::string_view name)\n"
    code += "{\n"
    for nameKey in (ENode.FullName, ENode.Name) :
        for _, node in TLS().NodeList.items() :
            if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
                if nameKey == ENode.Name and node[ENode.Name] == node[ENode.FullName] :
                    continue
                code += f"\tif (name == \"{node[nameKey]}\")\n"
                code += f"\t{{\n\t\tHashCode = typeid({node[ENode.FullName]}).hash_code();\n\t\treturn;\n\t}}\n"
    code += "}\n\n"
    
    code += "inline attribute_map_t pycppgen<void>::get_var_attributes(std::string_view name) const\n"
    code += "{\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            code += f"\tif (HashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::get_var_attributes(name);\n"
    code += "\treturn {};\n"
    code += "}\n\n"

    code += "inline void pycppgen<void>::for_each_var(auto visitor, uint32_t maxDepth) const\n"
    code += "{\n"
    for _, node in TLS().NodeList.items() :
        if ENode.Cpp in node and node[ENode.Cpp] and (node[ENode.Kind] == EKind.Class or node[ENode.Kind] == EKind.Struct) :
            code += f"\tif (HashCode == typeid({node[ENode.FullName]}).hash_code())\n"
            code += f"\t\treturn pycppgen<{node[ENode.FullName]}>::for_each_var(visitor, maxDepth);\n"
    code += "}\n\n"

    genPath = os.path.join(path, "pycppgen.gen.h")
    if IsFileDifferent(genPath, code) :
        atomic_print(f"writing {genPath}")
        with open(genPath, mode="wt", encoding="utf-8") as file :
            file.write(code)
        written.append(genPath)

    return written

def IsFileUpToDate(src : str | None, dst : str | None) :
    if src == None : return False
    if dst == None : return True

    if not os.path.exists(str(dst)) or not os.path.exists(str(src)) :
        return False

    srcTime = os.path.getmtime(str(src))
    dstTime = os.path.getmtime(str(dst))

    return srcTime < dstTime  

def IsOutputUpToDate(file : str) :
    #a header that only mentions _pyhlslgen writes no .gen.hlsli, so it is not missing one; the cache
    #knows which headers do write one
    cached = CachedPerFileData.get(ResolvePath(file))
    writesHlsl = HasHlslNodes(cached) if cached is not None else file in FilesWithPyHlslGenTag
    if writesHlsl :
        if not IsFileUpToDate(file, GetOutputFilePath(file, kHlslExtension)) :
            return False

    return IsFileUpToDate(file, GetOutputFilePath(file))

#whether a header's cached data has anything that goes into its .gen.hlsli
def HasHlslNodes(data) -> bool :
    if not isinstance(data, dict) or not "NodeList" in data :
        return False
    return any(isinstance(n, dict) and n.get(ENode.Hlsl, False) for n in data["NodeList"].values())

#.gen.hlsli path -> the headers that write it: this project's and its dependencies'. the files go to one
#folder shared by every project and are named by the header's base name alone, so two headers called
#Foo.h wrote the same Foo.gen.hlsli, the last one to run winning; and a Foo.h with no HLSL in it removed
#the other's file as its own stale output.
def CollectHlslOwners(dependencyCaches : dict) -> dict :
    owners = {}
    def add(file, data) :
        if HasHlslNodes(data) :
            owners.setdefault(GetOutputFilePath(file, kHlslExtension), set()).add(file)
    for file, data in PerFileData.items() :
        add(file, data)
    for dep, cache in dependencyCaches.items() :
        for file, data in cache.items() :
            path = pathlib.Path(file)
            if path.is_absolute() and path.is_relative_to(dep) :
                add(file, data)
    return owners

def FileContainsPyCppGenTag(file : str) :
    global FilesWithPyCppGenTag, FilesWithPyHlslGenTag

    if file in FilesWithPyCppGenTag :
        return FilesWithPyCppGenTag[file]

    if file in FilesWithPyHlslGenTag :
        return FilesWithPyHlslGenTag[file]

    if os.path.exists(file) :
        with open(file, "rb") as f :
            data = f.read()
            if data.find(b"_pyhlslgen") != -1 :
                FilesWithPyCppGenTag[file] = True
                FilesWithPyHlslGenTag[file] = True
                return True
            elif data.find(b"[[pycppgen") != -1 :
                FilesWithPyCppGenTag[file] = True
                return True

    FilesWithPyCppGenTag[file] = False
    return False

def IsFileDifferent(file, content) :
    if not os.path.exists(file) :
        return content != ""

    fileContent = ""
    with open(file, "rt", encoding="utf-8", errors="surrogateescape") as f :
        fileContent = f.read()
    
    return fileContent != content

def HashFile(file : str) -> str :
    with open(file, "rb") as f :
        return hashlib.sha1(f.read()).hexdigest()

#the content of what a header includes, as one hash: an include rewritten without its modification time moving
#past the cache's (the same race as a header's own) re-parses the header too. each file is read once a run.
#pycppgen.h and the generated outputs are left out: the generation itself rewrites them, from headers whose own
#content is already checked, and counting them would re-parse every header including one on every run
IncludeHashes : dict[str, str] = {}

def HashIncludes(files : list[str]) -> str :
    h = hashlib.sha1()
    for f in files :
        name = os.path.basename(f)
        if name == "pycppgen.h" or ".gen." in name :
            continue
        value = IncludeHashes.get(f)
        if value is None :
            value = HashFile(f) if os.path.exists(f) else "missing"
            IncludeHashes[f] = value
        h.update(f.encode("utf-8", "surrogateescape"))
        h.update(value.encode())
    return h.hexdigest()

#a tag of the header that no declaration read: libclang, stopped by something it could not make sense of, skipped
#what came after it (a class cut short), and its tagged members were left out of the reflection without a word.
#errors alone do not tell: headers parse with some (an include outside the given paths, a .gen.hlsli not written
#yet) and lose nothing. a tag left unread stops the generation, naming its line and the parse's errors
#only a tag on a line of its own: one trailing a declaration is read only in the AfterDecl mode, and is ignored otherwise
TAG_LINE_REGEX = re.compile(r"^\s*//\s*\$\[\[pycppgen(?![\w-])", flags=re.IGNORECASE)

def RefuseUnreadTags(tu, tmpPath : str, file : str) :
    tmp = ResolvePath(tmpPath)
    #the parsed copy carries the HLSL declarations ahead of the header's own lines
    offset = kHlslDeclarations.count("\n")
    read = { line - offset for (name, line) in TLS().ReadTagLines if name == tmp }
    with open(file, encoding="utf-8", errors="surrogateescape") as f :
        tagLines = [i + 1 for i, line in enumerate(f) if TAG_LINE_REGEX.match(line)]
    unread = [line for line in tagLines if line not in read]
    if not unread :
        return
    errors = [d for d in tu.diagnostics if d.severity >= clang.cindex.Diagnostic.Error and d.location.file is not None]
    report = "\n".join(f"  {file}({line}): a tag no declaration read" for line in unread)
    report += "".join(f"\n  parse error: {d.location.file.name}({d.location.line - (offset if ResolvePath(d.location.file.name) == tmp else 0)}): {d.spelling}" for d in errors[:20])
    raise RuntimeError(f"{file}: tagged declarations were not reflected (the parse stopped short of them?)\n{report}")

#The two builtins that MSVC 14.51's type_traits uses and a libclang before 19 does not have, stubbed for that libclang only:
#pycppgen reads declarations, never what those traits answer, and a newer libclang keeps its own builtins
def OldLibclangStubs() -> list :
    global _OldLibclangStubs
    if "_OldLibclangStubs" not in globals() :
        try :
            from importlib.metadata import version
            major = int(version("libclang").split(".")[0])
        except Exception :
            major = 0	#not the pip package: a system libclang, whose version is not known here; stub, as the older case is the one that fails
        _OldLibclangStubs = ["-D__is_layout_compatible(a,b)=false", "-D__is_pointer_interconvertible_base_of(a,b)=false"] if major < 19 else []
    return _OldLibclangStubs

def ProcessFile(file : str, compilerOptions, cacheFileTime: float) :
    global OutdatedFiles, FilesToCodeGen, PerFileData

    file = ResolvePath(file)

    if file in CachedPerFileData :
        PerFileData[file] = CachedPerFileData[file]
    else :
        PerFileData[file] = {}

    if not "IncludedFiles" in PerFileData[file] :
        PerFileData[file]["IncludedFiles"] = []

    isOutdated = file in OutdatedFiles or not os.path.exists(GetOutputFilePath(file))
    needsCodeGen = isOutdated
    needsParseTU = False

    #the header's content, against what the cached node list was parsed from. modification times alone
    #missed a header whose output was written just after it from an older copy of it: a generation running
    #while a merge rewrote the headers left a .gen.h newer than its header, made from the header before the
    #merge, and taken as current from then on (VkFramework #225's new members missing from the reflection)
    contentHash = HashFile(file)
    if PerFileData[file].get("ContentHash") != contentHash :
        needsParseTU = True
        needsCodeGen = True
        if not isOutdated and "ContentHash" in PerFileData[file] :
            atomic_print(f"changed since it was parsed: {file}")

    # if the input or output files are newer than the cache, force re-parsing
    if not IsFileUpToDate(file, CacheFile) or not IsFileUpToDate(GetOutputFilePath(file), CacheFile) :
        needsParseTU = True
        if not isOutdated :
            atomic_print(f"outdated cache entry for {file}")

    # if the file is outdated but has no cached NodeList (e.g. script was updated and
    # the old cache file still exists on disk), we must re-parse to rebuild the NodeList
    if isOutdated and "NodeList" not in PerFileData[file] :
        needsParseTU = True

    # a header's node list depends on what it includes, not only on its own text: whether a base class is
    # reflected, the value of an enumerator or an array size defined by a constant from elsewhere. a
    # changed include used to regenerate the header's output from its cached node list, so a base whose
    # tag was removed stayed a parent and a changed array size kept the old HLSL layout; now it re-parses.
    # (pycppgen.h is skipped: every global step rewrites it, and it holds nothing a header's parse reads)
    if not needsParseTU :
        for f in PerFileData[file]["IncludedFiles"] :
            if os.path.basename(f) == "pycppgen.h" :
                continue
            if not os.path.exists(f) or os.path.getmtime(f) > cacheFileTime :
                needsParseTU = True
                if not isOutdated :
                    atomic_print(f"outdated include {f} in {file}")
                break
    if not needsParseTU and PerFileData[file].get("IncludesHash") != HashIncludes(PerFileData[file]["IncludedFiles"]) :
        needsParseTU = True
        if not isOutdated and "IncludesHash" in PerFileData[file] :
            atomic_print(f"an include changed since it was parsed: {file}")

    tu = None
    tmpFilePath = None
    if needsParseTU :
        tu, tmpFilePath = ParseFile(file, compilerOptions)
        PerFileData[file]["ContentHash"] = contentHash

        includedFiles = []
        for f in tu.get_includes() :
            includedFiles.append(ResolvePath(f.include.name))
        PerFileData[file]["IncludedFiles"] = sorted(set(includedFiles))
        PerFileData[file]["IncludesHash"] = HashIncludes(PerFileData[file]["IncludedFiles"])

    if needsParseTU :
        TLS().ReadTagLines = set()
        ParseTranslationUnit(tu, tmpFilePath)
        PerFileData[file]["NodeList"] = TLS().NodeList
        RefuseUnreadTags(tu, tmpFilePath, file)

    if needsParseTU or needsCodeGen :
        FilesToCodeGen.add(file)

#A worker's exception is kept on its future until something asks for it, and nothing used to: a file
#that failed to parse or generate was simply missing afterwards, the run still exited 0, and the build
#failed later on an include that did not exist. Every failure is printed with its traceback, then the
#run fails, so the build stops here.
def ReportFailedFutures(futures : dict, what : str) :
    failed = 0
    for future, file in futures.items() :
        error = future.exception()
        if error is not None :
            failed += 1
            atomic_print(f"error {what} {file}:\n" + "".join(traceback.format_exception(error)))
    if failed > 0 :
        atomic_print(f"{failed} file(s) failed")
        sys.exit(1)

#the generator's own source file changed last. the cache used to be checked against pycppgen.py alone, so
#an update that changed only pyhlslgen.py or common.py kept every output it should have regenerated
def NewestScriptFile() -> str :
    scriptDir = os.path.dirname(os.path.abspath(inspect.getsourcefile(sys.modules[__name__])))
    scripts = [os.path.join(scriptDir, f) for f in ("pycppgen.py", "pyhlslgen.py", "common.py")]
    return max((f for f in scripts if os.path.exists(f)), key=os.path.getmtime)

def show_usage() :
        print("usage pycppgen.py <project-path> <options>")
        print("options:")
        print("    -I<include_dir>")
        print("    -D<definition>")
        print("    --I<include_dirs_separated_by_semicolons>")
        print("    --D<definitions_separated_by_semicolons>")
        print("    --P<dependency_dirs_separated_by_semicolons>")

def main(args : list) :
    global FilesToParse, PerFileData, ProjectPath, CacheFile, OutdatedFiles, CachedPerFileData, FilesToCodeGen, HlslOwners

    if len(args) < 1 :
        show_usage()
        exit(-1)

    ProjectPath = str(pathlib.Path(args[0]).resolve())

    Dependencies = []
    for arg in list(args[1:]) :
        if arg.startswith("--I") :
            args.remove(arg)
            arg = arg[3:]
            if not arg:
                print("error: no includes after --I. Did you add a space?")
                print("Expected format: --I<include_dirs_separated_by_semicolons>")
                exit(-1)
            for i in arg.split(";") :
                if not pathlib.Path(i).is_absolute() :
                    i = ResolvePath(os.path.join(ProjectPath, i))
                args.append(f"-I{i}")
        if arg.startswith("--D") :
            args.remove(arg)
            arg = arg[3:]
            if not arg:
                print("error: no defines after --D. Did you add a space?")
                print("Expected format: --D<definitions_separated_by_semicolons>")
                exit(-1)
            for i in arg.split(";") :
                args.append(f"-D{i}")
        if arg.startswith("--P") :
            args.remove(arg)
            arg = arg[3:]
            if not arg:
                print("error: no dependencies after --P. Did you add a space?")
                print("Expected format: --P<dependency_dirs_separated_by_semicolons>")
                exit(-1)
            for i in arg.split(";") :
                if not pathlib.Path(i).is_absolute() :
                    i = ResolvePath(os.path.join(ProjectPath, i))
                Dependencies.append(i)
                args.append(f"-I{i}")

    OutdatedFiles = set()
    FilesToCodeGen = set()
    CacheFile = os.path.join(ProjectPath, "pycppgen.cache")

    atomic_print("parsing path: " + ProjectPath)

    if os.path.exists(os.path.join(ProjectPath, "pycppgen.gen.cpp")):
        os.remove(os.path.join(ProjectPath, "pycppgen.gen.cpp"))

    #find headers with the pycppgen tag and the previously generated files
    FilesToParse = []
    OldGenFiles = []
    for root, _, files in os.walk(ProjectPath):
        for file in files:
            if file.endswith(".pycppgentmp") or file.find("__pycppgen_tmp") != -1:
                os.remove(os.path.join(root, file))
                continue
            if re.match(r".*\.h$", file) and not re.match(r".*\.gen.h$", file) :
                filePath = os.path.join(root, file)
                if FileContainsPyCppGenTag(filePath) :
                    FilesToParse.append(os.path.join(root, file))
            if file != "pycppgen.gen.h" and (re.match(r".*\.gen.h$", file) or re.match(fr".*\.gen.{kHlslExtension}$", file)) :
                OldGenFiles += [os.path.join(root, file)]
    
    compilerOptions = []
    if len(args) > 1 :
        compilerOptions = args[1:]

    GenFiles = list(map(lambda x : GetOutputFilePath(x), FilesToParse))
    GenFiles += list(map(lambda x : GetOutputFilePath(x, kHlslExtension), FilesToParse))
    OldGenFiles = list(map(lambda x : ResolvePath(x), OldGenFiles))

    #load cache. PreviousCache is kept even when it is outdated: it is the only record of which
    #.gen.hlsli this project wrote, and they live outside the project folder, where the walk above
    #does not find them
    PreviousCache = {}
    if os.path.exists(CacheFile) :
        with open(CacheFile, "rt") as file :
            try :
                PreviousCache = json.loads(file.read())
            except :
                PreviousCache = {}
    PreviousHlslFiles = { GetOutputFilePath(f, kHlslExtension) for f, d in PreviousCache.items() if IsModuleFile(f) and HasHlslNodes(d) }
    CachedPerFileData = PreviousCache
    cacheFileTime = os.path.getmtime(CacheFile) if PreviousCache else 0

    #if the script is newer than the cache, remove all files as we need to rebuild everything
    outdatedCache = False
    #the layout settings the cache was made with (pyhlslgen's LayoutSettings: the compiler that lays the HLSL structs out, the
    #vector array alignment), beside it: a change lays every struct out again, as a newer script does
    layoutSettingsFile = CacheFile + ".layout"
    previousLayoutSettings = ""
    if os.path.exists(layoutSettingsFile) :
        with open(layoutSettingsFile, "rt") as file :
            previousLayoutSettings = file.read().strip()
    layoutSettingsChanged = bool(PreviousCache) and previousLayoutSettings != LayoutSettings()
    if layoutSettingsChanged :
        atomic_print(f"HLSL layout settings changed ({previousLayoutSettings or 'none recorded'} -> {LayoutSettings()})")
    if layoutSettingsChanged or not IsFileUpToDate(NewestScriptFile(), CacheFile) :
        atomic_print("Outdated file cache")
        OutdatedFiles = set(FilesToParse)
        outdatedCache = True
    else :
        #mark the outdated files
        for file in FilesToParse :
            if not IsOutputUpToDate(file) :
                atomic_print("Outdated file: " + file)
                OutdatedFiles.add(file)

    FilesToRemove = list(set(OldGenFiles).difference(GenFiles))
     
    #an outdated cache is used for nothing but the stale-output cleanup at the end
    if outdatedCache :
        CachedPerFileData = {}
        cacheFileTime = 0

    PerFileData = {}

    if DebugMode :
        for file in FilesToParse :
            ProcessFile(file, compilerOptions, cacheFileTime)
    else :
        with ThreadPoolExecutor() as pool :
            futures = { pool.submit(ProcessFile, file, compilerOptions, cacheFileTime) : file for file in FilesToParse }
        ReportFailedFutures(futures, "parsing")

    DependencyCaches = {}
    for dep in Dependencies :
        depPath = ResolvePath(os.path.join(dep, "pycppgen.cache"))
        if os.path.exists(depPath) :
            with open(depPath, "rt") as file :
                try :
                    DependencyCaches[dep] = json.loads(file.read())
                except :
                    atomic_print("failed to load dependency data: " + dep)

    HlslOwners = CollectHlslOwners(DependencyCaches)
    collisions = { path : files for path, files in HlslOwners.items() if len(files) > 1 }
    for path, files in sorted(collisions.items()) :
        atomic_print(f"error: {', '.join(sorted(files))} all write {path}; rename one of them")
    if collisions :
        sys.exit(1)

    if DebugMode :
        for file in FilesToCodeGen :
            CodeGen(file)
    else :
        with ThreadPoolExecutor() as pool :
            futures = { pool.submit(CodeGen, file) : file for file in FilesToCodeGen }
        ReportFailedFutures(futures, "generating code for")

    for dep in Dependencies :
        if dep in DependencyCaches :
            PerFileData.update(DependencyCaches[dep])

    #clear data
    TLS().NodeList = {}

    for n, v in sorted(PerFileData.items()) : 
        if "NodeList" in v :
            TLS().NodeList.update(v["NodeList"])

    #generated on every run, and written only where the text changed. it used to run only when one of this
    #project's headers was outdated or the merged type list changed, but pycppgen.gen.h also names every
    #header's .gen.h by path, a dependency's included: when engine adbad8dd moved vkfw's Render/RenderPipeline
    #to Render/RenderGraph, sample's own headers and the type list were unchanged, so its pycppgen.gen.h kept
    #including the old paths. building the text is a few milliseconds even for the engine, and it cannot go
    #stale on anything it is made of, a missing or edited file included
    written = CodeGenGlobal(ProjectPath)
    if written :
        atomic_print(f"global code gen step, outdated files -> {sorted(OutdatedFiles)}")
    PerFileData["pycppgen.gen.h"] = TLS().NodeList

    #save cache
    with open(CacheFile, "wt") as file :
        #in path order: PerFileData fills in whichever order the worker threads finish, and the include
        #lists were sets, so the same input wrote a different cache every run. the node lists keep their
        #declaration order, which the generated code follows
        file.write(json.dumps({k : PerFileData[k] for k in sorted(PerFileData)}))
    with open(layoutSettingsFile, "wt") as file :
        file.write(LayoutSettings())

    #remove old files
    for file in FilesToRemove :
        if os.path.exists(file) :
            os.remove(file)

    #and the .gen.hlsli of headers that were renamed, deleted or lost their HLSL structs
    for hlslFile in sorted(PreviousHlslFiles) :
        if hlslFile not in HlslOwners and os.path.exists(hlslFile) :
            atomic_print(f"removing {hlslFile}")
            os.remove(hlslFile)

if __name__ == "__main__":
    main(sys.argv[1:])

