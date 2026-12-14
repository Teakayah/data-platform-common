{{- define "platform-app.networkpolicy" -}}
{{- if .Values.networkPolicy.enabled -}}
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
  {{- if .denyIngress }}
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
        {{- else }}
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Release.Namespace }}
        {{- end }}
        {{- if and .Values.ingress.enabled (ne .Values.ingress.controllerNamespace .Release.Namespace) }}
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Values.ingress.controllerNamespace | quote }}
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
    {{- range $peer := .Values.networkPolicy.egressPeers }}
    - to:
        {{- toYaml $peer.to | nindent 8 }}
      {{- with $peer.ports }}
      ports:
        {{- toYaml . | nindent 8 }}
      {{- end }}
    {{- end }}
    {{- range $p := .Values.networkPolicy.egressPorts }}
    - {{- with $.Values.networkPolicy.egressCidrs }}
      to:
        {{- range $cidr := . }}
        - ipBlock:
            cidr: {{ $cidr | quote }}
        {{- end }}
      {{- end }}
      ports:
        - protocol: TCP
          port: {{ $p }}
    {{- end }}
{{- end -}}
{{- end -}}
