const express = require('express');
const service = require('../services/alertService');

const router = express.Router();

router.get('/api/alerts', (req, res) => res.json(service.list()));
router.get('/api/alerts/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/alerts/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
