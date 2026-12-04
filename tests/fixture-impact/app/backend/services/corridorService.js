const store = new Map();

const list = () => [...store.values()];
const get = id => store.get(id);
const save = item => {
  const id = item.id || `COR-${store.size + 1}`;
  store.set(id, { ...item, id });
  return store.get(id);
};

module.exports = { list, get, save };
