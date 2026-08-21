const axios = require("axios");

const api = axios.create({
  baseURL: "http://127.0.0.1:5000",
  timeout: 15000,
});

(async () => {
  try {
    console.log("1) Listando rotas...");
    const routes = await api.get("/routes");
    console.log("OK, rotas:", routes.data.length);

    console.log("\n2) Criando fornecedor...");
    const forn = await api.post("/fornecedores/criar", {
      nome: "Fornecedor Teste",
      whatsapp: "5511999999999@c.us",
    });
    console.log("Fornecedor:", forn.data);

    console.log("\n3) Listando fornecedores...");
    const list = await api.get("/fornecedores/listar");
    console.log(list.data);

    console.log("\n✅ Teste API básico concluído.");
  } catch (e) {
    console.error("ERRO:", e.response?.status, e.response?.data || e.message);
  }
})();