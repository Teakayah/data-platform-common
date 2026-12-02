{{- define "platform-app.networkpolicy" -}}
{{- if .Values.networkPolicy.enabled -}}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ include "platform-app.fullname" . }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
spec:
  podSelector:
    matchLabels:
      {{- include "platform-app.selectorLabels" . | nindent 6 }}
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Release.Namespace }}
        {{- if and .Values.ingress.enabled (ne .Values.ingress.controllerNamespace .Release.Namespace) }}
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {{ .Values.ingress.controllerNamespace | quote }}
        {{- end }}
      ports:
        - protocol: TCP
          port: {{ default 8000 .Values.service.targetPort }}
  egress:
    {{- if .Values.networkPolicy.allowDns }}
    - ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    {{- end }}
    {{- range $p := .Values.networkPolicy.egressPorts }}
    - ports:
        - protocol: TCP
          port: {{ $p }}
    {{- end }}
{{- end -}}
{{- end -}}
