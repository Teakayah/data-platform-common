{{- define "platform-app.configmap" -}}
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ include "platform-app.fullname" . }}-config
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
data:
  ENVIRONMENT: {{ .Values.environment | quote }}
  {{- range $k, $v := .Values.config }}
  {{ $k }}: {{ $v | quote }}
  {{- end }}
{{- end -}}
