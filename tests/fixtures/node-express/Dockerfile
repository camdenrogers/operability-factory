FROM node:22-slim
WORKDIR /app
COPY . .
RUN npm install --omit=dev
CMD ["node", "index.js"]
