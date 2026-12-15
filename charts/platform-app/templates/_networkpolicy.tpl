{{- define "platform-app.networkpolicy" -}}
{{- $policy := .Values.networkPolicy -}}
{{- $dev := eq .Values.environment "development" -}}
{{- $component := default "app" .component -}}
{{- if and (not $dev) (not $policy.enabled) }}{{ fail "NetworkPolicy is required outside development" }}{{ end -}}
{{- if and (not $dev) (or $policy.egressPorts $policy.egressCidrs) }}
{{- fail "Replace legacy egressPorts/egressCidrs with networkPolicy.componentPeers or httpsCidrs" }}
{{- end -}}
{{- if $policy.enabled -}}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ include "platform-app.fullname" . }}{{ with .component }}-{{ . }}{{ end }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      {{- include "platform-app.selectorLabels" . | nindent 6 }}
      {{- with .component }}
      app.kubernetes.io/component: {{ . }}
      {{- end }}
  policyTypes:
    - Ingress
    - Egress
  {{- $clients := ternary $policy.apiClients (list) (eq $component "api") }}
  {{- if or .denyIngress (and (not $dev) (not .allowedIngressComponents) (not $clients) (not .Values.ingress.enabled)) }}
  ingress: []
  {{- else }}
  ingress:
    - from:
        {{- if .allowedIngressComponents }}
        {{- range $comp := .allowedIngressComponents }}
        - podSelector:
            matchLabels:
              {{- include "platform-app.selectorLabels" $ | nindent 14 }}
              app.kubernetes.io/component: {{ $comp }}
        {{- end }}
        {{- else if $dev }}
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Release.Namespace }}
        {{- end }}
        {{- range $client := $clients }}
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: {{ required "apiClients requires name" $client.name | quote }}
              app.kubernetes.io/instance: {{ default $.Release.Name $client.release | quote }}
              app.kubernetes.io/component: {{ required "apiClients requires component" $client.component | quote }}
        {{- end }}
        {{- if .Values.ingress.enabled }}
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Values.ingress.controllerNamespace | quote }}
          podSelector:
            matchLabels:
              {{- toYaml (default (dict "app.kubernetes.io/component" "controller") $policy.controllerPodLabels) | nindent 14 }}
        {{- end }}
      ports:
        - protocol: TCP
          port: {{ default 8000 .Values.service.targetPort }}
  {{- end }}
  egress:
    {{- if .Values.networkPolicy.allowDns }}
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ default "kube-system" .Values.networkPolicy.dnsNamespace | quote }}
          podSelector:
            matchLabels:
              k8s-app: {{ default "kube-dns" .Values.networkPolicy.dnsPodLabel | quote }}
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    {{- end }}
    {{- with .localApiPort }}
    - to:
        - podSelector:
            matchLabels:
              {{- include "platform-app.selectorLabels" $ | nindent 14 }}
              app.kubernetes.io/component: api
      ports:
        - protocol: TCP
          port: {{ . }}
    {{- end }}
    {{- range $target := $policy.apiTargets }}
    {{- if has $component (required "apiTargets requires components" $target.components) }}
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: {{ required "apiTargets requires name" $target.name | quote }}
              app.kubernetes.io/instance: {{ default $.Release.Name $target.release | quote }}
              app.kubernetes.io/component: api
      ports:
        - protocol: TCP
          port: {{ required "apiTargets requires port" $target.port }}
    {{- end }}
    {{- end }}
    {{- if ne $component "sync-job" }}
    - to:
        {{- if $policy.redisCidrs }}
        {{- range $cidr := $policy.redisCidrs }}
        - ipBlock:
            cidr: {{ $cidr | quote }}
        {{- end }}
        {{- else }}
        - podSelector:
            matchLabels:
              {{- if .Values.redis.enabled }}
              {{- include "platform-app.selectorLabels" . | nindent 14 }}
              app.kubernetes.io/component: redis
              {{- else }}
              {{- toYaml (default (dict "app.kubernetes.io/name" "redis") $policy.redisPodLabels) | nindent 14 }}
              {{- end }}
          {{- with $policy.redisNamespace }}
          namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ . | quote }}
          {{- end }}
        {{- end }}
      ports:
        - protocol: TCP
          port: {{ default 6379 .Values.redis.port }}
    {{- end }}
    {{- if $dev }}
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Release.Namespace | quote }}
      ports:
        {{- range $port := list 6379 8000 8010 8080 8090 }}
        - protocol: TCP
          port: {{ $port }}
        {{- end }}
    {{- end }}
    {{- with $policy.httpsCidrs }}
    - to:
        {{- range $cidr := . }}
        - ipBlock:
            cidr: {{ $cidr | quote }}
        {{- end }}
      ports:
        - protocol: TCP
          port: 443
    {{- end }}
    {{- $extra := get (default dict $policy.componentPeers) $component | default list }}
    {{- range $peer := concat (default list $policy.egressPeers) $extra }}
    - to:
        {{- toYaml (required "egress peer requires destinations" $peer.to) | nindent 8 }}
      ports:
        {{- toYaml (required "egress peer requires ports" $peer.ports) | nindent 8 }}
    {{- end }}
{{- end -}}
{{- end -}}
