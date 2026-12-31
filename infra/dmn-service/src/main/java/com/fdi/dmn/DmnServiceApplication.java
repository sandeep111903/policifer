package com.fdi.dmn;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.drools.io.ByteArrayResource;
import org.kie.api.io.Resource;
import org.kie.api.io.ResourceType;
import org.kie.dmn.api.core.DMNContext;
import org.kie.dmn.api.core.DMNDecisionResult;
import org.kie.dmn.api.core.DMNMessage;
import org.kie.dmn.api.core.DMNModel;
import org.kie.dmn.api.core.DMNResult;
import org.kie.dmn.api.core.DMNRuntime;
import org.kie.dmn.api.core.ast.InputDataNode;
import org.kie.dmn.core.internal.utils.DMNRuntimeBuilder;
import org.kie.dmn.validation.DMNValidator;
import org.kie.dmn.validation.DMNValidatorFactory;

import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilderFactory;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.StringReader;
import java.math.BigDecimal;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Executors;

/**
 * Custom ARM64-native Apache KIE DMN 1.5 REST Microservice for Standalone FDI (fdi_core).
 *
 * Exposes internal-only endpoints:
 *   GET  /q/health/ready
 *   POST /dmn/evaluate
 *   POST /dmn/validate
 *
 * Enforces XXE-safe XML parsing, 2 MiB size cap, exact BigDecimal precision (zero IEEE-754
 * float conversion), SHA-256 model lineage, and compiled DMNRuntime LRU caching.
 */
public final class DmnServiceApplication {

    private static final int MAX_BODY_BYTES = 2 * 1024 * 1024; // 2 MiB
    private static final int MAX_CACHE_ENTRIES = 64;
    private static final String BASELINE_KEY = "neutral-health-ifrs";
    private static final Map<String, String> BUNDLED_RESOURCES = Map.of(
        "neutral-health-ifrs", "/neutral-health-ifrs.dmn",
        "nl-bw2-sbr", "/nl-bw2-sbr.dmn",
        "uk-frs102", "/uk-frs102.dmn",
        "de-hgb", "/de-hgb.dmn",
        "policy-overlay-template", "/policy-overlay-template.dmn"
    );

    private static final Set<String> BOOLEAN_INPUTS = Set.of(
        "include_subordinated_in_debt",
        "wc_days_vat_adjust",
        "subordinated_to_bank",
        "goingConcernParagraph",
        "isCyclicalSector",
        "isFactoringOnly",
        "recourse"
    );
    private static final Set<String> STRING_INPUTS = Set.of(
        "interest_cover_basis",
        "assuranceType",
        "auditOpinion"
    );

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private record CompiledModel(DMNRuntime runtime, DMNModel model, String xmlSha256, String xml) {}

    private final Map<String, CompiledModel> runtimeCache = Collections.synchronizedMap(
        new LinkedHashMap<>(MAX_CACHE_ENTRIES + 1, 0.75f, true) {
            @Override
            protected boolean removeEldestEntry(Map.Entry<String, CompiledModel> eldest) {
                return size() > MAX_CACHE_ENTRIES;
            }
        }
    );

    private final CompiledModel baselineModel;
    private final Map<String, CompiledModel> bundledModels = new LinkedHashMap<>();
    private final DMNValidator dmnValidator;

    public DmnServiceApplication() throws Exception {
        for (Map.Entry<String, String> entry : BUNDLED_RESOURCES.entrySet()) {
            byte[] xmlBytes;
            try (InputStream is = DmnServiceApplication.class.getResourceAsStream(entry.getValue())) {
                if (is == null) {
                    throw new IllegalStateException("Missing classpath DMN resource: " + entry.getValue());
                }
                xmlBytes = is.readAllBytes();
            }
            String xml = new String(xmlBytes, StandardCharsets.UTF_8);
            CompiledModel compiled = compileXml(xml);
            this.bundledModels.put(entry.getKey(), compiled);
            this.runtimeCache.put(compiled.xmlSha256(), compiled);
        }
        this.baselineModel = this.bundledModels.get(BASELINE_KEY);
        if (this.baselineModel == null) {
            throw new IllegalStateException("Missing mandatory baseline model: " + BASELINE_KEY);
        }
        this.dmnValidator = DMNValidatorFactory.newValidator();
    }

    public static void main(String[] args) throws Exception {
        int port = Integer.parseInt(System.getenv().getOrDefault("DMN_PORT", "8090"));
        DmnServiceApplication app = new DmnServiceApplication();

        HttpServer server = HttpServer.create(new InetSocketAddress("0.0.0.0", port), 64);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        server.createContext("/q/health/ready", app::handleReady);
        server.createContext("/dmn/evaluate", app::handleEvaluate);
        server.createContext("/dmn/validate", app::handleValidate);
        server.start();

        System.out.printf(
            "FDI Apache KIE DMN 1.5 service listening on :%d (baseline=%s sha256=%s)%n",
            port, app.baselineModel.model().getName(), app.baselineModel.xmlSha256()
        );
    }

    private void handleReady(HttpExchange ex) throws IOException {
        String corrId = resolveCorrelationId(ex);
        if (!"GET".equalsIgnoreCase(ex.getRequestMethod())) {
            sendJson(ex, 405, corrId, Map.of("error", "Method Not Allowed"));
            return;
        }
        Map<String, String> bundledHashes = new LinkedHashMap<>();
        for (Map.Entry<String, CompiledModel> e : bundledModels.entrySet()) {
            bundledHashes.put(e.getKey(), e.getValue().xmlSha256());
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("status", "UP");
        body.put("engine", "apache-kie-dmn-1.5");
        body.put("baseline_model", baselineModel.model().getName());
        body.put("baseline_namespace", baselineModel.model().getNamespace());
        body.put("baseline_sha256", baselineModel.xmlSha256());
        body.put("bundled_models", bundledHashes);
        sendJson(ex, 200, corrId, body);
    }

    private void handleValidate(HttpExchange ex) throws IOException {
        String corrId = resolveCorrelationId(ex);
        if (!"POST".equalsIgnoreCase(ex.getRequestMethod())) {
            sendJson(ex, 405, corrId, Map.of("error", "Method Not Allowed"));
            return;
        }
        byte[] raw = readBoundedBody(ex);
        if (raw == null) {
            sendJson(ex, 413, corrId, Map.of("valid", false, "error_code", "PAYLOAD_TOO_LARGE", "detail", "DMN payload exceeds 2 MiB limit."));
            return;
        }
        try {
            Map<String, Object> req = MAPPER.readValue(raw, new TypeReference<>() {});
            String xml = extractString(req.get("dmn_xml"));
            if (xml == null || xml.isBlank()) {
                sendJson(ex, 400, corrId, Map.of("valid", false, "error_code", "MISSING_DMN_XML", "detail", "Field dmn_xml is required."));
                return;
            }
            if (xml.getBytes(StandardCharsets.UTF_8).length > MAX_BODY_BYTES) {
                sendJson(ex, 413, corrId, Map.of("valid", false, "error_code", "DMN_XML_TOO_LARGE", "detail", "DMN XML exceeds 2 MiB limit."));
                return;
            }

            // 1. Strict XXE-hardened XML parse before Apache KIE touches the document
            parseXmlSafe(xml);
            String sha = sha256Hex(xml);

            // 2. Apache KIE DMNValidator (Schema + Model + Compilation + Decision Table Analysis)
            List<DMNMessage> valMsgs;
            synchronized (dmnValidator) {
                valMsgs = dmnValidator.validate(
                    new StringReader(xml),
                    DMNValidator.Validation.VALIDATE_SCHEMA,
                    DMNValidator.Validation.VALIDATE_MODEL,
                    DMNValidator.Validation.VALIDATE_COMPILATION,
                    DMNValidator.Validation.ANALYZE_DECISION_TABLE
                );
            }

            List<String> errors = new ArrayList<>();
            List<String> warnings = new ArrayList<>();
            for (DMNMessage m : valMsgs) {
                String text = m.getSeverity() + ": " + m.getText();
                if (m.getSeverity() == DMNMessage.Severity.ERROR) {
                    errors.add(text);
                } else if (m.getSeverity() == DMNMessage.Severity.WARN) {
                    warnings.add(text);
                }
            }

            String modelName = null;
            String modelNamespace = null;
            int decisionCount = 0;
            int inputCount = 0;

            if (errors.isEmpty()) {
                CompiledModel cm = compileXml(xml);
                modelName = cm.model().getName();
                modelNamespace = cm.model().getNamespace();
                decisionCount = cm.model().getDecisions().size();
                inputCount = cm.model().getInputs().size();
            }

            Map<String, Object> resp = new LinkedHashMap<>();
            resp.put("valid", errors.isEmpty());
            resp.put("xml_sha256", sha);
            resp.put("model_name", modelName);
            resp.put("model_namespace", modelNamespace);
            resp.put("decision_count", decisionCount);
            resp.put("input_count", inputCount);
            resp.put("errors", errors);
            resp.put("warnings", warnings);
            sendJson(ex, 200, corrId, resp);
        } catch (SecurityException se) {
            sendJson(ex, 422, corrId, Map.of("valid", false, "error_code", "UNSAFE_XML_REJECTED", "errors", List.of(se.getMessage())));
        } catch (Exception e) {
            sendJson(ex, 422, corrId, Map.of("valid", false, "error_code", "DMN_VALIDATION_ERROR", "errors", List.of(e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName())));
        }
    }

    @SuppressWarnings("unchecked")
    private void handleEvaluate(HttpExchange ex) throws IOException {
        String corrId = resolveCorrelationId(ex);
        if (!"POST".equalsIgnoreCase(ex.getRequestMethod())) {
            sendJson(ex, 405, corrId, Map.of("error", "Method Not Allowed"));
            return;
        }
        byte[] raw = readBoundedBody(ex);
        if (raw == null) {
            sendJson(ex, 413, corrId, Map.of("error_code", "PAYLOAD_TOO_LARGE", "detail", "Request payload exceeds 2 MiB limit."));
            return;
        }

        long t0 = System.nanoTime();
        try {
            Map<String, Object> req = MAPPER.readValue(raw, new TypeReference<>() {});
            String dmnXml = extractString(req.get("dmn_xml"));
            String modelKey = extractString(req.get("model_key"));
            String decisionName = extractString(req.get("decision_name"));

            CompiledModel target;
            if (dmnXml != null && !dmnXml.isBlank()) {
                parseXmlSafe(dmnXml);
                String sha = sha256Hex(dmnXml);
                target = runtimeCache.get(sha);
                if (target == null) {
                    target = compileXml(dmnXml);
                    runtimeCache.put(sha, target);
                }
            } else if (modelKey == null || modelKey.isBlank()) {
                target = baselineModel;
            } else if (bundledModels.containsKey(modelKey)) {
                target = bundledModels.get(modelKey);
            } else {
                sendJson(ex, 404, corrId, Map.of("error_code", "DMN_MODEL_NOT_FOUND", "detail", "Unknown model_key: " + modelKey));
                return;
            }

            Map<String, Object> rawInputs = (req.get("inputs") instanceof Map<?, ?> m)
                ? (Map<String, Object>) m
                : Collections.emptyMap();

            DMNContext ctx = target.runtime().newContext();
            // Explicitly bind every declared model input to null so omitted optional/missing
            // inputs evaluate as FEEL null (triggering MISSING_INPUTS, never defaulting to 0).
            for (InputDataNode inputNode : target.model().getInputs()) {
                ctx.set(inputNode.getName(), null);
            }
            Map<String, Object> inputTrace = new LinkedHashMap<>();
            for (Map.Entry<String, Object> entry : rawInputs.entrySet()) {
                String k = entry.getKey();
                Object coerced = coerceInputValue(k, entry.getValue());
                ctx.set(k, coerced);
                inputTrace.put(k, serializeExact(coerced));
            }

            DMNResult result = (decisionName != null && !decisionName.isBlank())
                ? target.runtime().evaluateByName(target.model(), ctx, decisionName)
                : target.runtime().evaluateAll(target.model(), ctx);

            List<String> msgs = new ArrayList<>();
            for (DMNMessage m : result.getMessages()) {
                msgs.add(m.getLevel() + ": " + m.getText());
            }

            Map<String, Object> decisionsOut = new LinkedHashMap<>();
            for (DMNDecisionResult dr : result.getDecisionResults()) {
                decisionsOut.put(dr.getDecisionName(), serializeExact(dr.getResult()));
            }

            Object derivedObj = null;
            Object ratiosObj = null;
            Object regMetaObj = null;
            Object govObj = null;
            Object agg = decisionsOut.get("neutralHealthResult");
            if (agg instanceof Map<?, ?> aggMap) {
                derivedObj = aggMap.get("derived");
                ratiosObj = aggMap.get("ratios");
                regMetaObj = aggMap.get("regulatory_metadata");
            }
            Object poAgg = decisionsOut.get("policyOverlayResult");
            if (poAgg instanceof Map<?, ?> poMap) {
                if (ratiosObj == null) {
                    ratiosObj = poMap.get("ratios");
                }
                govObj = poMap.get("governance");
            }

            double elapsedMs = (System.nanoTime() - t0) / 1_000_000.0;

            Map<String, Object> resp = new LinkedHashMap<>();
            resp.put("status", result.hasErrors() ? "ERROR" : "OK");
            resp.put("model_name", target.model().getName());
            resp.put("model_namespace", target.model().getNamespace());
            resp.put("xml_sha256", target.xmlSha256());
            resp.put("derived", derivedObj);
            resp.put("ratios", ratiosObj);
            resp.put("regulatory_metadata", regMetaObj);
            resp.put("governance", govObj);
            resp.put("decisions", decisionsOut);
            resp.put("input_trace", inputTrace);
            resp.put("messages", msgs);
            resp.put("elapsed_ms", Math.round(elapsedMs * 1000.0) / 1000.0);

            sendJson(ex, result.hasErrors() ? 422 : 200, corrId, resp);
        } catch (SecurityException se) {
            sendJson(ex, 422, corrId, Map.of("error_code", "UNSAFE_XML_REJECTED", "detail", se.getMessage()));
        } catch (Exception e) {
            sendJson(ex, 422, corrId, Map.of("error_code", "DMN_EVALUATION_ERROR", "detail", e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName()));
        }
    }

    private static CompiledModel compileXml(String xml) {
        parseXmlSafe(xml);
        byte[] bytes = xml.getBytes(StandardCharsets.UTF_8);
        Resource res = new ByteArrayResource(bytes);
        res.setSourcePath("model.dmn");
        res.setTargetPath("model.dmn");
        res.setResourceType(ResourceType.DMN);

        DMNRuntime runtime = DMNRuntimeBuilder.fromDefaults()
            .buildConfiguration()
            .fromResources(List.of(res))
            .getOrElseThrow(e -> new IllegalArgumentException("DMN compilation failed: " + e.getMessage(), e));

        List<DMNModel> models = runtime.getModels();
        if (models.isEmpty()) {
            throw new IllegalArgumentException("No DMN model found in supplied XML.");
        }
        DMNModel model = models.get(0);
        if (model.hasErrors()) {
            StringBuilder sb = new StringBuilder("DMN model has compilation errors: ");
            for (DMNMessage m : model.getMessages(DMNMessage.Severity.ERROR)) {
                sb.append(m.getText()).append("; ");
            }
            throw new IllegalArgumentException(sb.toString());
        }
        return new CompiledModel(runtime, model, sha256Hex(xml), xml);
    }

    private static void parseXmlSafe(String xml) {
        try {
            DocumentBuilderFactory dbf = DocumentBuilderFactory.newInstance();
            dbf.setFeature(XMLConstants.FEATURE_SECURE_PROCESSING, true);
            dbf.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
            dbf.setFeature("http://xml.org/sax/features/external-general-entities", false);
            dbf.setFeature("http://xml.org/sax/features/external-parameter-entities", false);
            dbf.setFeature("http://apache.org/xml/features/nonvalidating/load-external-dtd", false);
            dbf.setXIncludeAware(false);
            dbf.setExpandEntityReferences(false);
            dbf.setNamespaceAware(true);
            dbf.newDocumentBuilder().parse(new ByteArrayInputStream(xml.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception e) {
            throw new SecurityException("XML rejected by XXE-safe parser: " + e.getMessage(), e);
        }
    }

    private static Object coerceInputValue(String key, Object val) {
        if (val == null) {
            return null;
        }
        if (BOOLEAN_INPUTS.contains(key)) {
            if (val instanceof Boolean b) {
                return b;
            }
            return Boolean.parseBoolean(val.toString());
        }
        if (STRING_INPUTS.contains(key)) {
            return val.toString();
        }
        if (val instanceof BigDecimal bd) {
            return bd;
        }
        if (val instanceof Number n) {
            return new BigDecimal(n.toString());
        }
        if (val instanceof Boolean b) {
            return b;
        }
        if (val instanceof String s) {
            String trimmed = s.trim();
            if (trimmed.isEmpty()) {
                return null;
            }
            try {
                return new BigDecimal(trimmed);
            } catch (NumberFormatException ignored) {
                return trimmed;
            }
        }
        return val;
    }

    @SuppressWarnings("unchecked")
    private static Object serializeExact(Object obj) {
        if (obj == null) {
            return null;
        }
        if (obj instanceof BigDecimal bd) {
            return bd.toPlainString();
        }
        if (obj instanceof Map<?, ?> map) {
            Map<String, Object> out = new LinkedHashMap<>();
            for (Map.Entry<?, ?> e : map.entrySet()) {
                out.put(String.valueOf(e.getKey()), serializeExact(e.getValue()));
            }
            return out;
        }
        if (obj instanceof List<?> list) {
            List<Object> out = new ArrayList<>(list.size());
            for (Object item : list) {
                out.add(serializeExact(item));
            }
            return out;
        }
        return obj;
    }

    private static byte[] readBoundedBody(HttpExchange ex) throws IOException {
        try (InputStream is = ex.getRequestBody()) {
            byte[] buf = is.readNBytes(MAX_BODY_BYTES + 1);
            if (buf.length > MAX_BODY_BYTES) {
                return null;
            }
            return buf;
        }
    }

    private static String resolveCorrelationId(HttpExchange ex) {
        String cid = ex.getRequestHeaders().getFirst("X-Correlation-ID");
        return (cid != null && !cid.isBlank()) ? cid : UUID.randomUUID().toString();
    }

    private static String extractString(Object v) {
        return (v instanceof String s) ? s : null;
    }

    private static String sha256Hex(String text) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest(text.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private static void sendJson(HttpExchange ex, int status, String corrId, Object payload) throws IOException {
        byte[] bytes = MAPPER.writeValueAsBytes(payload);
        ex.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        ex.getResponseHeaders().set("X-Correlation-ID", corrId);
        ex.sendResponseHeaders(status, bytes.length);
        try (OutputStream os = ex.getResponseBody()) {
            os.write(bytes);
        }
    }
}
