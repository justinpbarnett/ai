package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"go/ast"
	"go/parser"
	"go/printer"
	"go/scanner"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

type FileMetrics struct {
	Path               string   `json:"path"`
	Lang               string   `json:"lang"`
	IsTest             bool     `json:"is_test"`
	CodeSLOC           int      `json:"code_sloc"`
	CommentLines       int      `json:"comment_lines"`
	BlankLines         int      `json:"blank_lines"`
	ASTNodes           int      `json:"ast_nodes"`
	FuncCount          int      `json:"func_count"`
	ExportedCount      int      `json:"exported_count"`
	MaxFuncSLOC        int      `json:"max_func_sloc"`
	SumCogComplexity   int      `json:"sum_cog_complexity"`
	MaxFuncCog         int      `json:"max_func_cog"`
	MaxNesting         int      `json:"max_nesting"`
	AvgASTNodesPerLine float64  `json:"avg_ast_nodes_per_line"`
	Directives         []string `json:"directives"`
}

type Candidate struct {
	Kind       string `json:"kind"`
	Lane       string `json:"lane"`
	Action     string `json:"action"`
	File       string `json:"file"`
	Line       int    `json:"line"`
	EndLine    int    `json:"end_line"`
	Symbol     string `json:"symbol"`
	EstSavings int    `json:"est_savings"`
	Detail     string `json:"detail"`
}

type ScanOutput struct {
	Files              []FileMetrics     `json:"files"`
	Candidates         []Candidate       `json:"candidates"`
	LockedTests        []string          `json:"locked_tests"`
	LockedFiles        []string          `json:"locked_files"`
	LockedFingerprints map[string]string `json:"locked_fingerprints"`
}

type MutateLoc struct {
	Found        bool   `json:"found"`
	InsertOffset int    `json:"insert_offset"`
	ReturnStmt   string `json:"return_stmt"`
	StartLine    int    `json:"start_line"`
	EndLine      int    `json:"end_line"`
	Error        string `json:"error,omitempty"`
}

type blockLoc struct {
	file       string
	start, end int
	isTest     bool
}

type parsedFile struct {
	rel, dir string
	isTest   bool
	fset     *token.FileSet
	file     *ast.File
	src      []byte
	hasCode  []bool
}

var (
	skipDirs        = map[string]bool{".git": true, "vendor": true, "node_modules": true, ".shrink": true, "testdata": true}
	directiveRe     = regexp.MustCompile(`(?i)^\s*(//|/\*)\s*(go:|raven-lint:|nolint|lint:|SPDX-|Copyright\b|License\b|Code generated\b|SAFETY:|INVARIANT:)`)
	keepCmtRe       = regexp.MustCompile(`(?i)(go:|raven-lint:|nolint|lint:|SPDX-|Copyright\b|License\b|Code generated\b|SAFETY:|INVARIANT:|NOTE:|TODO:|FIXME:|HACK:|BUG:|CVE-\d+|GHSA-|https?://)`)
	lockedRe        = regexp.MustCompile(`(?i)(fuzz|invariant|shrink:lock|security|\bauth\b|\bauthz\b|\bauthn\b|\brbac\b|\bacl\b|\bcsrf\b|\bxss\b|\bsqli\b|\bssrf\b|injection|crypto|cve[-_]?\d{4}|ghsa[-_][a-z0-9]{4}|bypass|tamper|exploit|bounty|regression|symlink|overflow|migration|contract|concurrent|concurrency|\brace\b|hardening|sanitiz|rapid\.Check|testing/quick|fc\.assert)`)
	lockedMinimalRe = regexp.MustCompile(`(?i)(fuzz|invariant|shrink:lock|cve[-_]?\d{4}|ghsa[-_][a-z0-9]{4}|rapid\.Check|testing/quick|fc\.assert)`)
	lockedBodyRe    = regexp.MustCompile(`(?i)\b(rapid\.Check|quick\.Check|testing/quick|fc\.assert)\b`)
	assertRe        = regexp.MustCompile(`^(Error|Errorf|Fatal|Fatalf|Fail|FailNow|Equal|NotEqual|True|False|Nil|NotNil|Contains|Len|Empty|NotEmpty|Panics|NotPanics|ErrorIs|ErrorAs|ErrorContains|DeepEqual|Diff|Compare)$`)
	weakErrRe       = regexp.MustCompile(`^(NoError|RequireNoError)$`)
	mockRe          = regexp.MustCompile(`^(EXPECT|AssertExpectations|AssertCalled|AssertNumberOfCalls|On|Times|AnyTimes|MinTimes|MaxTimes)$`)
)

func newCand(kind, lane, action, file string, start, end int, sym string, savings int, detail string) Candidate {
	return Candidate{Kind: kind, Lane: lane, Action: action, File: file, Line: start, EndLine: end, Symbol: sym, EstSavings: savings, Detail: detail}
}

func main() {
	mutateFile := flag.String("mutate-loc", "", "locate Go function for mutation")
	funcName := flag.String("func", "", "function name (Func or Type.Method)")
	lockMode := flag.String("lock-mode", "standard", "LOCKED test matching mode (standard|minimal)")
	flag.Parse()
	if *mutateFile != "" {
		_ = json.NewEncoder(os.Stdout).Encode(findMutateLoc(*mutateFile, *funcName))
		return
	}
	if flag.NArg() < 1 {
		fmt.Fprintln(os.Stderr, "usage: go_scan [-lock-mode standard|minimal] <target>")
		os.Exit(2)
	}
	out, err := scanTarget(flag.Arg(0), *lockMode)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	_ = json.NewEncoder(os.Stdout).Encode(out)
}

func collectGoFiles(target string) (string, []string, error) {
	info, err := os.Stat(target)
	if err != nil {
		return "", nil, err
	}
	if !info.IsDir() {
		if strings.HasSuffix(target, ".go") {
			return filepath.Dir(target), []string{target}, nil
		}
		return filepath.Dir(target), nil, nil
	}
	var paths []string
	err = filepath.WalkDir(target, func(p string, d fs.DirEntry, e error) error {
		if e != nil {
			return nil
		}
		if d.IsDir() {
			if p != target && (skipDirs[d.Name()] || strings.HasPrefix(d.Name(), ".")) {
				return filepath.SkipDir
			}
			return nil
		}
		if strings.HasSuffix(d.Name(), ".go") {
			paths = append(paths, p)
		}
		return nil
	})
	sort.Strings(paths)
	return target, paths, err
}

func scanTarget(target, lockMode string) (ScanOutput, error) {
	root, paths, err := collectGoFiles(target)
	if err != nil {
		return ScanOutput{}, err
	}
	out := ScanOutput{
		Files: []FileMetrics{}, Candidates: []Candidate{}, LockedTests: []string{},
		LockedFiles: []string{}, LockedFingerprints: map[string]string{},
	}
	var parsed []parsedFile
	pkgProdRefs := map[string]map[string]int{}
	pkgTestRefs := map[string]map[string]int{}
	repoProdRefs := map[string]int{}
	repoTestRefs := map[string]int{}
	pkgTrivial := map[string]map[string]bool{}
	cloneMap := map[string][]blockLoc{}
	_, goModErr := os.Stat(filepath.Join(root, "go.mod"))
	isModuleRoot := goModErr == nil

	for _, p := range paths {
		src, err := os.ReadFile(p)
		if err != nil {
			continue
		}
		fset := token.NewFileSet()
		af, err := parser.ParseFile(fset, p, src, parser.ParseComments)
		if err != nil {
			continue
		}
		rel, _ := filepath.Rel(root, p)
		rel = filepath.ToSlash(rel)
		isTest, dir := strings.HasSuffix(p, "_test.go"), filepath.Dir(p)
		codeLines, cmtLines, blankLines, directives, hasCode := classifyLines(fset, src)
		parsed = append(parsed, parsedFile{rel, dir, isTest, fset, af, src, hasCode})

		nodes := countASTNodes(af)
		fc, exp, maxFSLOC, sumCog, maxCog, maxNest := analyzeDecls(fset, af, hasCode, isTest, rel, dir, pkgTrivial, &out.Candidates)
		avg := 0.0
		if codeLines > 0 {
			avg = float64(nodes) / float64(codeLines)
		}
		out.Files = append(out.Files, FileMetrics{
			Path: rel, Lang: "go", IsTest: isTest, CodeSLOC: codeLines, CommentLines: cmtLines, BlankLines: blankLines,
			ASTNodes: nodes, FuncCount: fc, ExportedCount: exp, MaxFuncSLOC: maxFSLOC,
			SumCogComplexity: sumCog, MaxFuncCog: maxCog, MaxNesting: maxNest, AvgASTNodesPerLine: avg, Directives: directives,
		})
		if !isTest && codeLines > 400 {
			out.Candidates = append(out.Candidates, newCand("god_file", "prod", "SPLIT", rel, 1, codeLines, filepath.Base(rel), codeLines/5, fmt.Sprintf("%d code SLOC (>400)", codeLines)))
		}
		if !isTest {
			if c := narratingCommentCandidate(fset, af, rel); c != nil {
				out.Candidates = append(out.Candidates, *c)
			}
		}
		if pkgProdRefs[dir] == nil {
			pkgProdRefs[dir] = map[string]int{}
			pkgTestRefs[dir] = map[string]int{}
		}
		if isTest {
			collectIdentRefs(af, pkgTestRefs[dir], repoTestRefs)
		} else {
			collectIdentRefs(af, pkgProdRefs[dir], repoProdRefs)
		}
		collectCloneWindows(fset, af, rel, isTest, cloneMap)
	}

	activeLockedRe := lockedRe
	if lockMode == "minimal" {
		activeLockedRe = lockedMinimalRe
	}
	for _, pf := range parsed {
		if !pf.isTest {
			emitHelperCandidates(pf, pkgProdRefs[pf.dir], pkgTestRefs[pf.dir], repoProdRefs, repoTestRefs, isModuleRoot, &out.Candidates)
		} else {
			analyzeTestFile(pf, pkgTrivial[pf.dir], activeLockedRe, &out)
		}
	}
	emitDuplicateCandidates(cloneMap, &out.Candidates)
	sort.Strings(out.LockedTests)
	sort.Strings(out.LockedFiles)
	return out, nil
}

func isInternalPath(rel string) bool {
	return strings.HasPrefix(rel, "internal/") || strings.Contains(rel, "/internal/")
}

func emitHelperCandidates(pf parsedFile, pkgProd, pkgTest, repoProd, repoTest map[string]int, isModuleRoot bool, cands *[]Candidate) {
	inInternal := isModuleRoot && isInternalPath(pf.rel)
	for _, d := range pf.file.Decls {
		fd, ok := d.(*ast.FuncDecl)
		if !ok || fd.Recv != nil || fd.Body == nil {
			continue
		}
		name := fd.Name.Name
		if name == "init" || name == "main" || name == "_" {
			continue
		}
		sloc := declCodeLines(pf.fset, fd, pf.hasCode)
		s, e := pf.fset.Position(fd.Pos()).Line, pf.fset.Position(fd.End()).Line
		if !fd.Name.IsExported() {
			pRefs, tRefs := pkgProd[name], pkgTest[name]
			if pRefs == 0 && tRefs == 0 {
				*cands = append(*cands, newCand("dead_helper", "prod", "DELETE", pf.rel, s, e, name, sloc, "unexported helper with 0 package callers"))
			} else if pRefs == 0 && tRefs > 0 {
				*cands = append(*cands, newCand("test_only_symbol", "prod", "DELETE", pf.rel, s, e, name, sloc, fmt.Sprintf("unexported helper called only by tests (%d test refs, 0 prod callers)", tRefs)))
			} else if pRefs+tRefs == 1 && sloc <= 20 {
				*cands = append(*cands, newCand("single_caller_helper", "prod", "INLINE", pf.rel, s, e, name, max(sloc/2, 2), fmt.Sprintf("unexported helper (%d SLOC) with 1 caller", sloc)))
			}
			continue
		}
		if !inInternal {
			continue
		}
		pRefs, tRefs := repoProd[name], repoTest[name]
		if pRefs == 0 && tRefs == 0 {
			*cands = append(*cands, newCand("dead_internal_export", "prod", "DELETE", pf.rel, s, e, name, sloc, "internal/ exported func with 0 module callers"))
		} else if pRefs == 0 && tRefs > 0 {
			*cands = append(*cands, newCand("test_only_symbol", "prod", "DELETE", pf.rel, s, e, name, sloc, fmt.Sprintf("internal/ exported func called only by tests (%d test refs, 0 prod callers)", tRefs)))
		}
	}
}

func emitDuplicateCandidates(cloneMap map[string][]blockLoc, cands *[]Candidate) {
	hashes := make([]string, 0, len(cloneMap))
	for h := range cloneMap {
		hashes = append(hashes, h)
	}
	sort.Strings(hashes)
	seenSpan := map[string]bool{}
	for _, h := range hashes {
		var prodLocs []blockLoc
		for _, l := range cloneMap[h] {
			if !l.isTest {
				prodLocs = append(prodLocs, l)
			}
		}
		if len(prodLocs) < 2 {
			continue
		}
		sort.Slice(prodLocs, func(i, j int) bool {
			if prodLocs[i].file != prodLocs[j].file {
				return prodLocs[i].file < prodLocs[j].file
			}
			return prodLocs[i].start < prodLocs[j].start
		})
		var disjoint []blockLoc
		lastEnd := map[string]int{}
		for _, l := range prodLocs {
			if prev, ok := lastEnd[l.file]; ok && l.start <= prev {
				continue
			}
			disjoint = append(disjoint, l)
			lastEnd[l.file] = l.end
		}
		if len(disjoint) < 2 {
			continue
		}
		key := fmt.Sprintf("%s:%d", disjoint[0].file, disjoint[0].start/5)
		if seenSpan[key] {
			continue
		}
		seenSpan[key] = true
		var peers []string
		for _, l := range disjoint[1:min(4, len(disjoint))] {
			peers = append(peers, fmt.Sprintf("%s:%d-%d", l.file, l.start, l.end))
		}
		est := max((disjoint[0].end-disjoint[0].start+1)*(len(disjoint)-1), 5)
		*cands = append(*cands, newCand("duplicate_block", "prod", "DEDUPE", disjoint[0].file, disjoint[0].start, disjoint[0].end, fmt.Sprintf("block@L%d", disjoint[0].start), est, fmt.Sprintf("%d clones (%s)", len(disjoint), strings.Join(peers, ", "))))
	}
}

func classifyLines(fset *token.FileSet, src []byte) (int, int, int, []string, []bool) {
	file := fset.AddFile("", fset.Base(), len(src))
	var s scanner.Scanner
	s.Init(file, src, nil, scanner.ScanComments)
	totalLines := strings.Count(string(src), "\n") + 1
	if len(src) == 0 {
		totalLines = 0
	} else if src[len(src)-1] == '\n' {
		totalLines--
	}
	hasCode, hasCmt := make([]bool, totalLines+2), make([]bool, totalLines+2)
	directives := []string{}
	for {
		pos, tok, lit := s.Scan()
		if tok == token.EOF {
			break
		}
		if tok == token.SEMICOLON && lit == "\n" {
			continue
		}
		line := file.Position(pos).Line
		marks := hasCode
		if tok == token.COMMENT {
			marks = hasCmt
			if directiveRe.MatchString(lit) {
				directives = append(directives, strings.TrimSpace(lit))
			}
		}
		for l := line; l <= line+strings.Count(lit, "\n") && l <= totalLines; l++ {
			marks[l] = true
		}
	}
	code, cmt, blank := 0, 0, 0
	for l := 1; l <= totalLines; l++ {
		if hasCode[l] {
			code++
		} else if hasCmt[l] {
			cmt++
		} else {
			blank++
		}
	}
	return code, cmt, blank, directives, hasCode
}

func countASTNodes(f *ast.File) int {
	n := 0
	ast.Inspect(f, func(node ast.Node) bool {
		switch node.(type) {
		case nil, *ast.Comment, *ast.CommentGroup:
			return false
		}
		n++
		return true
	})
	return n
}

func canonicalNodeHash(fset *token.FileSet, node ast.Node) string {
	var buf bytes.Buffer
	_ = printer.Fprint(&buf, fset, node)
	sum := sha256.Sum256(buf.Bytes())
	return hex.EncodeToString(sum[:8])
}

func analyzeDecls(fset *token.FileSet, f *ast.File, hasCode []bool, isTest bool, rel, dir string, pkgTrivial map[string]map[string]bool, cands *[]Candidate) (int, int, int, int, int, int) {
	fc, exp, maxFSLOC, sumCog, maxCog, maxNest := 0, 0, 0, 0, 0, 0
	if pkgTrivial[dir] == nil {
		pkgTrivial[dir] = map[string]bool{}
	}
	for _, d := range f.Decls {
		switch x := d.(type) {
		case *ast.GenDecl:
			for _, sp := range x.Specs {
				if ts, ok := sp.(*ast.TypeSpec); ok && ts.Name.IsExported() {
					exp++
				} else if vs, ok := sp.(*ast.ValueSpec); ok {
					for _, id := range vs.Names {
						if id.IsExported() {
							exp++
						}
					}
				}
			}
		case *ast.FuncDecl:
			fc++
			if x.Name.IsExported() {
				exp++
			}
			if x.Body == nil {
				continue
			}
			sloc := declCodeLines(fset, x, hasCode)
			cog, nest := calcCogComplexity(x.Body)
			maxFSLOC, sumCog, maxCog, maxNest = max(maxFSLOC, sloc), sumCog+cog, max(maxCog, cog), max(maxNest, nest)
			if isTest {
				continue
			}
			if cog == 0 && len(x.Body.List) <= 2 && sloc <= 5 {
				pkgTrivial[dir][x.Name.Name] = true
			}
			s, e := fset.Position(x.Pos()).Line, fset.Position(x.End()).Line
			if sloc > 80 || cog > 15 {
				*cands = append(*cands, newCand("god_function", "prod", "SIMPLIFY", rel, s, e, x.Name.Name, max(sloc/4, 10), fmt.Sprintf("%d SLOC, cog=%d, nesting=%d", sloc, cog, nest)))
			}
			if x.Recv == nil && cog == 0 && isShallowWrapper(x) {
				*cands = append(*cands, newCand("shallow_wrapper", "prod", "INLINE", rel, s, e, x.Name.Name, sloc, "1-2 stmt pass-through forwarding wrapper"))
			}
		}
	}
	return fc, exp, maxFSLOC, sumCog, maxCog, maxNest
}

func isShallowWrapper(fd *ast.FuncDecl) bool {
	if fd.Body == nil || len(fd.Body.List) == 0 || len(fd.Body.List) > 2 || fd.Name.Name == "main" || fd.Name.Name == "init" {
		return false
	}
	switch s := fd.Body.List[len(fd.Body.List)-1].(type) {
	case *ast.ReturnStmt:
		if len(s.Results) == 1 {
			_, ok := s.Results[0].(*ast.CallExpr)
			return ok
		}
	case *ast.ExprStmt:
		_, ok := s.X.(*ast.CallExpr)
		return ok && len(fd.Body.List) == 1
	}
	return false
}

func countBoolOps(e ast.Expr) int {
	var ops []token.Token
	var collect func(ast.Expr)
	collect = func(cur ast.Expr) {
		switch x := cur.(type) {
		case *ast.BinaryExpr:
			if x.Op == token.LAND || x.Op == token.LOR {
				collect(x.X)
				ops = append(ops, x.Op)
				collect(x.Y)
			}
		case *ast.ParenExpr:
			collect(x.X)
		}
	}
	collect(e)
	n := 0
	for i, op := range ops {
		if i == 0 || ops[i-1] != op {
			n++
		}
	}
	return n
}

func calcCogComplexity(body *ast.BlockStmt) (int, int) {
	cog, maxNest := 0, 0
	var walkStmt func(ast.Stmt, int)
	walkBlock := func(b *ast.BlockStmt, nest int) {
		if b != nil {
			for _, s := range b.List {
				walkStmt(s, nest)
			}
		}
	}
	addNest := func(b *ast.BlockStmt, nest int) {
		cog += 1 + nest
		maxNest = max(maxNest, nest+1)
		walkBlock(b, nest+1)
	}
	walkExpr := func(e ast.Expr, nest int) {
		if e == nil {
			return
		}
		ast.Inspect(e, func(n ast.Node) bool {
			if fl, ok := n.(*ast.FuncLit); ok {
				walkBlock(fl.Body, nest+1)
				return false
			}
			return true
		})
	}
	walkStmt = func(st ast.Stmt, nest int) {
		if st == nil {
			return
		}
		maxNest = max(maxNest, nest)
		switch s := st.(type) {
		case *ast.IfStmt:
			cog += countBoolOps(s.Cond)
			walkExpr(s.Cond, nest)
			addNest(s.Body, nest)
			for cur := s.Else; cur != nil; {
				if e, ok := cur.(*ast.IfStmt); ok {
					cog += 1 + countBoolOps(e.Cond)
					walkExpr(e.Cond, nest)
					walkBlock(e.Body, nest+1)
					cur = e.Else
				} else if b, ok := cur.(*ast.BlockStmt); ok {
					cog++
					walkBlock(b, nest+1)
					cur = nil
				} else {
					cur = nil
				}
			}
		case *ast.ForStmt:
			cog += countBoolOps(s.Cond)
			addNest(s.Body, nest)
		case *ast.RangeStmt:
			addNest(s.Body, nest)
		case *ast.SwitchStmt:
			addNest(s.Body, nest)
		case *ast.TypeSwitchStmt:
			addNest(s.Body, nest)
		case *ast.SelectStmt:
			addNest(s.Body, nest)
		case *ast.CaseClause:
			for _, cs := range s.Body {
				walkStmt(cs, nest)
			}
		case *ast.CommClause:
			for _, cs := range s.Body {
				walkStmt(cs, nest)
			}
		case *ast.BlockStmt:
			walkBlock(s, nest)
		case *ast.BranchStmt:
			if s.Label != nil {
				cog++
			}
		case *ast.LabeledStmt:
			walkStmt(s.Stmt, nest)
		case *ast.DeferStmt:
			walkExpr(s.Call, nest)
		case *ast.GoStmt:
			walkExpr(s.Call, nest)
		case *ast.AssignStmt:
			for _, r := range s.Rhs {
				walkExpr(r, nest)
			}
		case *ast.ExprStmt:
			walkExpr(s.X, nest)
		case *ast.ReturnStmt:
			for _, r := range s.Results {
				walkExpr(r, nest)
			}
		}
	}
	walkBlock(body, 0)
	return cog, maxNest
}

func collectIdentRefs(f *ast.File, pkgRefs, repoRefs map[string]int) {
	declNames := map[*ast.Ident]bool{}
	for _, d := range f.Decls {
		if fd, ok := d.(*ast.FuncDecl); ok && fd.Recv == nil {
			declNames[fd.Name] = true
		}
	}
	ast.Inspect(f, func(n ast.Node) bool {
		if sel, ok := n.(*ast.SelectorExpr); ok {
			if sel.Sel != nil {
				repoRefs[sel.Sel.Name]++
			}
			ast.Inspect(sel.X, func(inner ast.Node) bool {
				if id, ok := inner.(*ast.Ident); ok && !declNames[id] {
					pkgRefs[id.Name]++
					repoRefs[id.Name]++
				}
				return true
			})
			return false
		}
		if id, ok := n.(*ast.Ident); ok && !declNames[id] {
			pkgRefs[id.Name]++
			repoRefs[id.Name]++
		}
		return true
	})
}

func collectCloneWindows(fset *token.FileSet, f *ast.File, rel string, isTest bool, cloneMap map[string][]blockLoc) {
	const win = 5
	addHash := func(key string, start, end int) {
		if len(key) < 80 {
			return
		}
		sum := sha256.Sum256([]byte(key))
		h := hex.EncodeToString(sum[:8])
		cloneMap[h] = append(cloneMap[h], blockLoc{file: rel, start: start, end: end, isTest: isTest})
	}
	ast.Inspect(f, func(n ast.Node) bool {
		if fd, ok := n.(*ast.FuncDecl); ok && fd.Body != nil && len(fd.Body.List) < win && declLines(fset, fd) >= 5 {
			addHash(normalizeNode(fd.Body), fset.Position(fd.Pos()).Line, fset.Position(fd.End()).Line)
		}
		b, ok := n.(*ast.BlockStmt)
		if !ok || len(b.List) < win {
			return true
		}
		norm := make([]string, len(b.List))
		for i, st := range b.List {
			norm[i] = normalizeNode(st)
		}
		for i := 0; i <= len(b.List)-win; i++ {
			addHash(strings.Join(norm[i:i+win], ";"), fset.Position(b.List[i].Pos()).Line, fset.Position(b.List[i+win-1].End()).Line)
		}
		return true
	})
}

func normalizeNode(n ast.Node) string {
	var b strings.Builder
	ast.Inspect(n, func(cur ast.Node) bool {
		if cur == nil {
			return false
		}
		switch x := cur.(type) {
		case *ast.Ident:
			b.WriteString("ID ")
		case *ast.BasicLit:
			b.WriteString("LIT ")
		case *ast.BinaryExpr:
			b.WriteString("BIN(" + x.Op.String() + ") ")
		case *ast.UnaryExpr:
			b.WriteString("UN(" + x.Op.String() + ") ")
		case *ast.AssignStmt:
			b.WriteString("AS(" + x.Tok.String() + ") ")
		default:
			t := fmt.Sprintf("%T", cur)
			if i := strings.LastIndex(t, "."); i >= 0 {
				t = t[i+1:]
			}
			b.WriteString(t + " ")
		}
		return true
	})
	return b.String()
}

func narratingCommentCandidate(fset *token.FileSet, f *ast.File, rel string) *Candidate {
	docGroups := map[*ast.CommentGroup]bool{f.Doc: true}
	for _, d := range f.Decls {
		if fd, ok := d.(*ast.FuncDecl); ok && fd.Doc != nil && fd.Name.IsExported() {
			docGroups[fd.Doc] = true
		} else if gd, ok := d.(*ast.GenDecl); ok && gd.Doc != nil {
			docGroups[gd.Doc] = true
		}
	}
	count, firstLine := 0, 0
	for _, cg := range f.Comments {
		if docGroups[cg] || strings.TrimSpace(cg.Text()) == "" {
			continue
		}
		raw := ""
		for _, c := range cg.List {
			raw += c.Text + "\n"
		}
		if keepCmtRe.MatchString(raw) {
			continue
		}
		count += len(cg.List)
		if firstLine == 0 {
			firstLine = fset.Position(cg.Pos()).Line
		}
	}
	if count >= 5 {
		c := newCand("narrating_comments", "prod", "COMMENT", rel, firstLine, firstLine, filepath.Base(rel), count, fmt.Sprintf("%d non-directive narrating comment lines", count))
		return &c
	}
	return nil
}

func scoreGoTestBody(body *ast.BlockStmt, trivial map[string]bool) (strong, weak, mock, helperT, sub, priv, pub, triv, nonTriv int) {
	ast.Inspect(body, func(n ast.Node) bool {
		ce, ok := n.(*ast.CallExpr)
		if !ok {
			return true
		}
		switch fn := ce.Fun.(type) {
		case *ast.SelectorExpr:
			sel := fn.Sel.Name
			if sel == "Run" {
				sub++
			} else if assertRe.MatchString(sel) {
				strong++
			} else if weakErrRe.MatchString(sel) {
				weak++
			} else if mockRe.MatchString(sel) {
				mock++
			} else if ast.IsExported(sel) {
				pub++
			} else {
				priv++
			}
		case *ast.Ident:
			cname := fn.Name
			if cname == "panic" {
				strong++
			}
			if !ast.IsExported(cname) {
				if passesTestingT(ce.Args) {
					helperT++
				} else {
					priv++
				}
			} else {
				pub++
			}
			if trivial != nil && trivial[cname] {
				triv++
			} else if cname != "len" && cname != "make" && cname != "append" && cname != "new" && cname != "string" {
				nonTriv++
			}
		}
		return true
	})
	return
}

func analyzeTestFile(pf parsedFile, trivial map[string]bool, lockRe *regexp.Regexp, out *ScanOutput) {
	fileLocked := lockRe.MatchString(pf.rel)
	if fileLocked {
		out.LockedFiles = append(out.LockedFiles, pf.rel)
	}
	isSamePkg := !strings.HasSuffix(pf.file.Name.Name, "_test")
	type testSig struct {
		name       string
		start, end int
		shingles   map[string]bool
	}
	var sigs []testSig
	fileLockedFuncs := 0

	for _, d := range pf.file.Decls {
		fd, ok := d.(*ast.FuncDecl)
		if !ok || fd.Body == nil || fd.Recv != nil {
			continue
		}
		name := fd.Name.Name
		isFuzz, isTestFn := strings.HasPrefix(name, "Fuzz"), strings.HasPrefix(name, "Test")
		if !isFuzz && !isTestFn {
			continue
		}
		doc := ""
		if fd.Doc != nil {
			doc = fd.Doc.Text()
		}
		sOff, eOff := pf.fset.Position(fd.Pos()).Offset, pf.fset.Position(fd.End()).Offset
		fnSrc := ""
		if sOff >= 0 && eOff <= len(pf.src) && sOff < eOff {
			fnSrc = string(pf.src[sOff:eOff])
		}
		var fnComments strings.Builder
		for _, cg := range pf.file.Comments {
			if cg.Pos() >= fd.Pos() && cg.End() <= fd.End() {
				fnComments.WriteString(cg.Text())
				fnComments.WriteByte('\n')
			}
		}
		if isFuzz || fileLocked || lockRe.MatchString(name) || lockRe.MatchString(doc) || lockRe.MatchString(fnComments.String()) || lockedBodyRe.MatchString(fnSrc) {
			key := pf.rel + ":" + name
			out.LockedTests = append(out.LockedTests, key)
			out.LockedFingerprints[key] = canonicalNodeHash(pf.fset, fd.Body)
			fileLockedFuncs++
			continue
		}
		sloc := declCodeLines(pf.fset, fd, pf.hasCode)
		start, end := pf.fset.Position(fd.Pos()).Line, pf.fset.Position(fd.End()).Line
		strong, weak, mock, helperT, sub, priv, pub, triv, nonTriv := scoreGoTestBody(fd.Body, trivial)
		if strong == 0 && sub == 0 && helperT == 0 {
			detail := "0 assertions in test body"
			if weak > 0 {
				detail = "only weak err-nil assertions, no state/output check"
			}
			out.Candidates = append(out.Candidates, newCand("weak_assertion_test", "test", "DELETE", pf.rel, start, end, name, sloc, detail))
		}
		if mock >= 2 && strong == 0 {
			out.Candidates = append(out.Candidates, newCand("mock_heavy_test", "test", "DELETE", pf.rel, start, end, name, sloc, fmt.Sprintf("%d mock interaction calls with 0 state assertions", mock)))
		}
		if isSamePkg && priv > 0 && pub == 0 {
			out.Candidates = append(out.Candidates, newCand("private_whitebox_test", "test", "DELETE", pf.rel, start, end, name, sloc, "same-package test calls only unexported symbols"))
		}
		if triv > 0 && nonTriv == 0 {
			out.Candidates = append(out.Candidates, newCand("trivial_target_test", "test", "DELETE", pf.rel, start, end, name, sloc, "targets only trivial CC=1 helper/accessor"))
		}
		if sh := nodeShingles(fd.Body); len(sh) >= 6 {
			sigs = append(sigs, testSig{name, start, end, sh})
		}
	}
	if fileLocked && fileLockedFuncs == 0 {
		out.LockedTests = append(out.LockedTests, pf.rel+":*")
	}

	reported := map[int]bool{}
	for i := range sigs {
		if reported[i] {
			continue
		}
		var peers []string
		for j := i + 1; j < len(sigs); j++ {
			if jaccard(sigs[i].shingles, sigs[j].shingles) > 0.75 {
				peers = append(peers, sigs[j].name)
				reported[j] = true
			}
		}
		if len(peers) > 0 {
			out.Candidates = append(out.Candidates, newCand("sibling_clone_test", "test", "CONSOLIDATE", pf.rel, sigs[i].start, sigs[i].end, sigs[i].name, (sigs[i].end-sigs[i].start+1)*len(peers)/2, fmt.Sprintf("merge with %s into table-driven t.Run", strings.Join(peers, ", "))))
		}
	}
}

func passesTestingT(args []ast.Expr) bool {
	for _, a := range args {
		if id, ok := a.(*ast.Ident); ok && (id.Name == "t" || id.Name == "tb") {
			return true
		}
	}
	return false
}

func nodeShingles(n ast.Node) map[string]bool {
	toks := strings.Fields(normalizeNode(n))
	out := map[string]bool{}
	for i := 0; i+2 < len(toks); i++ {
		out[toks[i]+"|"+toks[i+1]+"|"+toks[i+2]] = true
	}
	return out
}

func jaccard(a, b map[string]bool) float64 {
	if len(a) == 0 || len(b) == 0 {
		return 0
	}
	inter := 0
	for k := range a {
		if b[k] {
			inter++
		}
	}
	return float64(inter) / float64(len(a)+len(b)-inter)
}

func declLines(fset *token.FileSet, d ast.Node) int {
	return fset.Position(d.End()).Line - fset.Position(d.Pos()).Line + 1
}

func declCodeLines(fset *token.FileSet, d ast.Node, hasCode []bool) int {
	s, e, n := fset.Position(d.Pos()).Line, fset.Position(d.End()).Line, 0
	for l := s; l <= e && l < len(hasCode); l++ {
		if hasCode[l] {
			n++
		}
	}
	return n
}

func findMutateLoc(filePath, target string) MutateLoc {
	src, err := os.ReadFile(filePath)
	if err != nil {
		return MutateLoc{Error: err.Error()}
	}
	fset := token.NewFileSet()
	af, err := parser.ParseFile(fset, filePath, src, 0)
	if err != nil {
		return MutateLoc{Error: err.Error()}
	}
	for _, d := range af.Decls {
		fd, ok := d.(*ast.FuncDecl)
		if !ok || fd.Body == nil {
			continue
		}
		fullName := fd.Name.Name
		if fd.Recv != nil && len(fd.Recv.List) > 0 {
			fullName = recvTypeName(fd.Recv.List[0].Type) + "." + fd.Name.Name
		}
		if target != fd.Name.Name && target != fullName {
			continue
		}
		return MutateLoc{
			Found: true, InsertOffset: fset.Position(fd.Body.Lbrace).Offset + 1,
			ReturnStmt: buildZeroReturn(fd.Type.Results, src, fset),
			StartLine:  fset.Position(fd.Pos()).Line, EndLine: fset.Position(fd.End()).Line,
		}
	}
	return MutateLoc{Found: false, Error: "function not found: " + target}
}

func recvTypeName(expr ast.Expr) string {
	switch t := expr.(type) {
	case *ast.StarExpr:
		return recvTypeName(t.X)
	case *ast.Ident:
		return t.Name
	case *ast.IndexExpr:
		return recvTypeName(t.X)
	case *ast.IndexListExpr:
		return recvTypeName(t.X)
	}
	return ""
}

func buildZeroReturn(results *ast.FieldList, src []byte, fset *token.FileSet) string {
	if results == nil || len(results.List) == 0 || len(results.List[0].Names) > 0 {
		return "if true { return }"
	}
	var decls, vars []string
	idx := 0
	for _, field := range results.List {
		typeSrc := string(src[fset.Position(field.Type.Pos()).Offset:fset.Position(field.Type.End()).Offset])
		for range max(len(field.Names), 1) {
			v := fmt.Sprintf("_shrinkZero%d", idx)
			idx++
			decls = append(decls, fmt.Sprintf("var %s %s", v, typeSrc))
			vars = append(vars, v)
		}
	}
	return fmt.Sprintf("if true { %s; return %s }", strings.Join(decls, "; "), strings.Join(vars, ", "))
}
