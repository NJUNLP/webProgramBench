// Route-export helper for Vikunja.
//
// Endpoint facts come from the framework's own runtime registration: the same
// routes.NewEcho() + routes.RegisterRoutes() path used by the `web` command
// builds the exact Echo router the server serves.  Echo's Router().Routes() is
// the authoritative registry and includes:
//
//   - every /api/v1 route (including routes registered by package init),
//   - every /api/v2 Huma operation (the Huma Echo adapter mounts each operation
//     as a raw Echo route; AutoPatch's synthesised PATCHes are therefore
//     included as well),
//   - raw routes Huma cannot model (/api/v1|v2/ws, /api/v2/mcp), health,
//     feeds, .well-known and the framework's own docs/spec/schema handlers.
//
// This tool only extracts the official (path, method) registration data and
// groups identical paths.  It does not infer handlers, permissions or methods
// from file names.  Per-route native metadata (method/path/name/parameter
// names) is written verbatim to the optional --native file; the Huma OpenAPI
// document is fetched from the live server and reconciled by
// reconcile-swagger.py rather than reconstructed here.
//
// The contract document (stdout) is:
//
//	{"version":1,"created":"...","website":"vikunja",
//	 "endpoints":[{"path":"/api/v1/tasks/:id","methods":["GET","PATCH"]}]}
//
// Only JSON is written to stdout.  Vikunja's logger is redirected to stderr
// while the configuration is loaded and the router is registered.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"sort"
	"strings"
	"time"

	"code.vikunja.io/api/pkg/config"
	"code.vikunja.io/api/pkg/routes"

	"github.com/labstack/echo/v5"
)

const websiteID = "vikunja"

// Deterministic method order used by the endpoint contract.
var methodOrder = map[string]int{
	"GET":     0,
	"POST":    1,
	"PUT":     2,
	"PATCH":   3,
	"DELETE":  4,
	"HEAD":    5,
	"OPTIONS": 6,
	"TRACE":   7,
	"CONNECT": 8,
}

type endpoint struct {
	Path    string   `json:"path"`
	Methods []string `json:"methods"`
}

type endpointDocument struct {
	Version   int        `json:"version"`
	Created   string     `json:"created"`
	Website   string     `json:"website"`
	Source    string     `json:"source"`
	Endpoints []endpoint `json:"endpoints"`
}

type nativeRoute struct {
	Method     string   `json:"method"`
	Path       string   `json:"path"`
	Name       string   `json:"name,omitempty"`
	Parameters []string `json:"parameters,omitempty"`
}

type nativeDocument struct {
	Version int           `json:"version"`
	Created string        `json:"created"`
	Website string        `json:"website"`
	Source  string        `json:"source"`
	Routes  []nativeRoute `json:"routes"`
}

func normaliseMethod(method string) string {
	return strings.ToUpper(strings.TrimSpace(method))
}

func methodLess(left, right string) bool {
	leftRank, leftKnown := methodOrder[left]
	rightRank, rightKnown := methodOrder[right]
	switch {
	case leftKnown && rightKnown:
		return leftRank < rightRank
	case leftKnown:
		return true
	case rightKnown:
		return false
	default:
		return left < right
	}
}

func main() {
	nativePath := flag.String("native", "", "optional path for the ungrouped native route registry")
	flag.Parse()

	// Pin the same config file the container entrypoint uses.  The file is
	// already mounted at this path; environment overrides (VIKUNJA_*) still
	// apply exactly as they do for the web process.
	configPath := os.Getenv("WCS_VIKUNJA_CONFIG")
	if configPath == "" {
		configPath = "/etc/vikunja/config.yml"
	}
	if _, err := os.Stat(configPath); err == nil {
		config.SetConfigFile(configPath)
	}

	// Vikunja's logger defaults to stdout.  Keep stdout for the JSON contract:
	// while init/registration may log, send os.Stdout to stderr, then restore.
	stdout := os.Stdout
	os.Stdout = os.Stderr
	config.InitConfig()

	router := routes.NewEcho()
	routes.RegisterRoutes(router)
	os.Stdout = stdout

	created := time.Now().UTC().Format(time.RFC3339)

	grouped := make(map[string]map[string]struct{})
	native := make([]nativeRoute, 0, 512)
	for _, route := range router.Router().Routes() {
		// Echo registers synthetic not-found entries for groups with middleware
		// in some configurations; they are not HTTP operations.
		if route.Method == echo.RouteNotFound {
			continue
		}
		path := strings.TrimSpace(route.Path)
		method := normaliseMethod(route.Method)
		if path == "" || method == "" {
			continue
		}
		if _, ok := grouped[path]; !ok {
			grouped[path] = make(map[string]struct{})
		}
		grouped[path][method] = struct{}{}

		params := append([]string(nil), route.Parameters...)
		native = append(native, nativeRoute{
			Method:     method,
			Path:       path,
			Name:       route.Name,
			Parameters: params,
		})
	}

	paths := make([]string, 0, len(grouped))
	for path := range grouped {
		paths = append(paths, path)
	}
	sort.Strings(paths)

	endpoints := make([]endpoint, 0, len(paths))
	for _, path := range paths {
		methods := make([]string, 0, len(grouped[path]))
		for method := range grouped[path] {
			methods = append(methods, method)
		}
		sort.Slice(methods, func(i, j int) bool { return methodLess(methods[i], methods[j]) })
		endpoints = append(endpoints, endpoint{Path: path, Methods: methods})
	}

	sort.Slice(native, func(i, j int) bool {
		if native[i].Path != native[j].Path {
			return native[i].Path < native[j].Path
		}
		if native[i].Method != native[j].Method {
			return methodLess(native[i].Method, native[j].Method)
		}
		return native[i].Name < native[j].Name
	})

	if *nativePath != "" {
		document := nativeDocument{
			Version: 1,
			Created: created,
			Website: websiteID,
			Source:  "runtime Echo Router().Routes()",
			Routes:  native,
		}
		if err := writeJSON(*nativePath, document); err != nil {
			fmt.Fprintf(os.Stderr, "routes-export: write %s: %v\n", *nativePath, err)
			os.Exit(1)
		}
	}

	document := endpointDocument{
		Version:   1,
		Created:   created,
		Website:   websiteID,
		Source:    "runtime Echo Router().Routes()",
		Endpoints: endpoints,
	}
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetIndent("", "  ")
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(document); err != nil {
		fmt.Fprintf(os.Stderr, "routes-export: encode stdout: %v\n", err)
		os.Exit(1)
	}
}

func writeJSON(path string, value any) error {
	file, err := os.Create(path)
	if err != nil {
		return err
	}
	defer file.Close()

	encoder := json.NewEncoder(file)
	encoder.SetIndent("", "  ")
	encoder.SetEscapeHTML(false)
	return encoder.Encode(value)
}
