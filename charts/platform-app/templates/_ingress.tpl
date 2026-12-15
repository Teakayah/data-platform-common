{{- define "platform-app.ingress" -}}
{{- if .Values.ingress.enabled -}}
{{- $component := default "app" .component -}}
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: {{ include "platform-app.fullname" . }}
  namespace: {{ .Release.Namespace }}
  labels:
    {{- include "platform-app.labels" . | nindent 4 }}
    app.kubernetes.io/component: ingress
  annotations:
    {{- include "platform-app.upstreamTLS" . | nindent 4 }}
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
    nginx.ingress.kubernetes.io/proxy-send-timeout: "3600"
    nginx.ingress.kubernetes.io/proxy-buffering: "off"
    nginx.ingress.kubernetes.io/proxy-http-version: "1.1"
    {{- if and .Values.ingress.stickySession .Values.ingress.stickySession.enabled }}
    nginx.ingress.kubernetes.io/affinity: "cookie"
    nginx.ingress.kubernetes.io/session-cookie-name: {{ default "PLATFORM_AFFINITY" .Values.ingress.stickySession.cookieName | quote }}
    nginx.ingress.kubernetes.io/session-cookie-samesite: "Lax"
    nginx.ingress.kubernetes.io/session-cookie-httponly: "true"
    {{- if .Values.ingress.tls.enabled }}
    nginx.ingress.kubernetes.io/session-cookie-secure: "true"
    {{- end }}
    {{- end }}
    {{- if .Values.ingress.privateCidrs }}
    nginx.ingress.kubernetes.io/whitelist-source-range: {{ join "," .Values.ingress.privateCidrs | quote }}
    {{- end }}
    {{- if and .Values.ingress.tls.enabled .Values.ingress.tls.clusterIssuer }}
    cert-manager.io/cluster-issuer: {{ .Values.ingress.tls.clusterIssuer | quote }}
    {{- end }}
    {{- with .Values.ingress.annotations }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
spec:
  {{- if .Values.ingress.className }}
  ingressClassName: {{ .Values.ingress.className }}
  {{- end }}
  {{- if .Values.ingress.tls.enabled }}
  tls:
    - hosts:
        - {{ .Values.ingress.host }}
      secretName: {{ .Values.ingress.tls.secretName }}
  {{- end }}
  rules:
    - host: {{ .Values.ingress.host }}
      http:
        paths:
          {{- with .extraIngressPaths }}
          {{- toYaml . | nindent 10 }}
          {{- end }}
          - path: /
            pathType: Prefix
            backend:
              service:
                name: {{ include "platform-app.fullname" . }}-{{ $component }}
                port:
                  number: {{ default 8000 .Values.service.port }}
{{- end -}}
{{- end -}}
