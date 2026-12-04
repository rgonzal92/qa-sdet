const express = require('express');
const service = require('../services/closureService');

const router = express.Router();

router.get('/api/closures', (req, res) => res.json(service.list()));
router.get('/api/closures/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/closures/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
